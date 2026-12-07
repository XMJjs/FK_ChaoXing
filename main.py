# -*- coding: utf-8 -*-
import argparse
import configparser
import enum
import os
import sys
import threading
import time
import traceback
from dataclasses import dataclass
from typing import Any

from api.timeutil import configure_beijing_timezone

configure_beijing_timezone()

from tqdm import tqdm
from api.answer import Tiku
from api.base import Chaoxing, Account, SessionManager, StudyResult
from api.exceptions import LoginError, InputFormatError
from api.logger import logger
from api.notification import Notification
from api.task_result import RESULT_ENV, write_result
from api.live import Live
from api.live_process import LiveProcessor
from api.process import increase_learning_count_for_course

try:
    from queue import PriorityQueue, ShutDown
except ImportError:
    from queue import PriorityQueue


    class ShutDown(Exception):
        pass


class ChapterResult(enum.Enum):
    SUCCESS = 0,
    ERROR = 1,
    NOT_OPEN = 2,
    PENDING = 3


def log_error(func):
    def wrapper(*args, **kwargs):
        try:
            func(*args, **kwargs)
        except BaseException as e:
            logger.error(f"Error in thread {threading.current_thread().name}: {e}")
            traceback.print_exception(type(e), e, e.__traceback__)
            raise

    return wrapper


def str_to_bool(value):
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "y", "on"}


def validate_jobs(value: Any) -> int:
    """验证章节并发数，确保任务处理器至少启动一个工作线程。"""
    if isinstance(value, bool):
        raise InputFormatError("章节并发数必须是大于等于 1 的整数")
    try:
        jobs = int(value)
    except (TypeError, ValueError) as e:
        raise InputFormatError("章节并发数必须是大于等于 1 的整数") from e
    if jobs < 1:
        raise InputFormatError("章节并发数必须是大于等于 1 的整数")
    return jobs


def validate_video_mode(value: Any) -> str:
    """验证视频处理模式。"""
    mode = str(value or "normal").strip().lower()
    if mode not in {"normal", "replay_all"}:
        raise InputFormatError("视频处理模式必须是 normal 或 replay_all")
    return mode


def should_prompt_runtime_options() -> bool:
    """仅无参数启动时，在登录后显示任务与播放速度选择。"""
    return len(sys.argv) == 1


def prompt_runtime_options(common_config: dict[str, Any]) -> None:
    """在交互启动时选择章节并发数、播放速度和视频处理方式。"""
    while True:
        choice = input(
            "\n请选择任务执行方式：\n"
            "1. 单任务（一次只处理一个章节）\n"
            "2. 多任务（同时处理多个章节）\n"
            "请输入 1 或 2: "
        ).strip()
        if choice == "1":
            common_config["jobs"] = 1
            break
        if choice == "2":
            while True:
                raw_jobs = input("请输入同时进行的章节数（>=2，直接回车使用 4）: ").strip()
                if not raw_jobs:
                    common_config["jobs"] = 4
                    break
                try:
                    jobs = int(raw_jobs)
                except ValueError:
                    print("输入无效，请输入不小于 2 的整数。")
                    continue
                if jobs < 2:
                    print("多任务模式的章节数不能小于 2。")
                    continue
                common_config["jobs"] = jobs
                break
            break
        print("输入无效，请输入 1 或 2。")

    while True:
        choice = input("是否启用倍速播放？(y/n): ").strip().lower()
        if choice in {"y", "yes", "是"}:
            while True:
                raw_speed = input("请输入播放倍速（1.0-2.0）: ").strip()
                try:
                    speed = float(raw_speed)
                except ValueError:
                    print("输入无效，请输入 1.0 到 2.0 之间的数字。")
                    continue
                if not 1.0 <= speed <= 2.0:
                    print("播放倍速必须在 1.0 到 2.0 之间。")
                    continue
                common_config["speed"] = speed
                break
            break
        if choice in {"n", "no", "否"}:
            common_config["speed"] = 1.0
            break
        print("输入无效，请输入 y 或 n。")

    while True:
        choice = input(
            "请选择视频处理方式：\n"
            "1. 正常模式（只处理未完成视频，并从历史进度续播）\n"
            "2. 全部重看（所有视频从 0 秒开始完整观看）\n"
            "请输入 1 或 2: "
        ).strip()
        if choice == "1":
            common_config["video_mode"] = "normal"
            break
        if choice == "2":
            common_config["video_mode"] = "replay_all"
            break
        print("输入无效，请输入 1 或 2。")

    logger.info(
        "已选择 {}模式，并发章节数: {}，播放速度: {}x，视频处理: {}",
        "单任务" if common_config["jobs"] == 1 else "多任务",
        common_config["jobs"],
        common_config["speed"],
        "全部从头重看" if common_config["video_mode"] == "replay_all" else "正常续播",
    )


def parse_args():
    """解析命令行参数"""
    parser = argparse.ArgumentParser(
        description="Samueli924/chaoxing",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )

    parser.add_argument("--use-cookies", action="store_true", help="使用cookies登录")

    parser.add_argument(
        "-c", "--config", type=str, default=None, help="使用配置文件运行程序"
    )
    parser.add_argument("-u", "--username", type=str, default=None, help="手机号账号")
    parser.add_argument("-p", "--password", type=str, default=None, help="登录密码")
    parser.add_argument(
        "-l", "--list", type=str, default=None, help="要学习的课程ID列表, 以 , 分隔"
    )
    parser.add_argument(
        "-s", "--speed", type=float, default=1.0, help="播放倍速（1 为原速，最大 2）"
    )
    parser.add_argument(
        "-j", "--jobs", type=int, default=4, help="同时进行的章节数（1 为单任务，默认 4）"
    )
    parser.add_argument(
        "--video-mode",
        choices=["normal", "replay_all"],
        default="normal",
        help="视频处理方式：normal 正常续播，replay_all 所有视频从头完整观看",
    )
    parser.add_argument(
        "--force-video-time",
        action="store_true",
        help="完整累积音视频时长：从头重播已完成音视频",
    )

    parser.add_argument(
        "-v",
        "--verbose",
        "--debug",
        action="store_true",
        help="启用调试模式, 输出DEBUG级别日志",
    )
    parser.add_argument(
        "-a", "--notopen-action", type=str, default="retry",
        choices=["retry", "ask", "continue"],
        help="遇到关闭任务点时的行为: retry-重试, ask-询问, continue-继续"
    )

    parser.add_argument("--auto-sign", action="store_true", help="自动签到")
    parser.add_argument(
        "--retry-interval", type=float, default=1.0, help="重试等待时间, 单位秒 (默认1.0)"
    )

    parser.add_argument(
        "-lc",
        "--add-learning-count",
        action="store_true",
        help="开启章节学习次数增加模式",
    )
    parser.add_argument(
        "-tc",
        "--target-count",
        type=int,
        default=100,
        help="章节学习次数目标总次数 (默认100)",
    )

    # 在解析之前捕获 -h 的行为
    if len(sys.argv) == 2 and sys.argv[1] in {"-h", "--help"}:
        parser.print_help()
        sys.exit(0)

    return parser.parse_args()


def load_config_from_file(config_path):
    """从配置文件加载设置"""
    config = configparser.ConfigParser(interpolation=None)
    config.read(config_path, encoding="utf8")

    common_config: dict[str, Any] = {}
    tiku_config: dict[str, Any] = {}
    notification_config: dict[str, Any] = {}

    # 检查并读取common节
    if config.has_section("common"):
        common_config = dict(config.items("common"))
        # 处理course_list，将字符串转换为列表
        if "course_list" in common_config and common_config["course_list"]:
            common_config["course_list"] = [item.strip() for item in common_config["course_list"].split(",") if
                                            item.strip()]
        # 处理speed，将字符串转换为浮点数
        if "speed" in common_config:
            common_config["speed"] = float(common_config["speed"])
        if "jobs" in common_config:
            common_config["jobs"] = int(common_config["jobs"])
        common_config["video_mode"] = validate_video_mode(common_config.get("video_mode", "normal"))
        # 处理notopen_action，设置默认值为retry
        if "notopen_action" not in common_config:
            common_config["notopen_action"] = "retry"
        if "retry_interval" in common_config:
            common_config["retry_interval"] = float(common_config["retry_interval"])
        else:
            common_config["retry_interval"] = 1.0
        if "use_cookies" in common_config:
            common_config["use_cookies"] = str_to_bool(common_config["use_cookies"])
        if "add_learning_count" in common_config:
            common_config["add_learning_count"] = str_to_bool(common_config["add_learning_count"])
        if "target_count" in common_config:
            common_config["target_count"] = int(common_config["target_count"])
        common_config["force_video_time"] = str_to_bool(
            common_config.get("force_video_time", False)
        )
        if "username" in common_config and common_config["username"] is not None:
            common_config["username"] = common_config["username"].strip()
        if "password" in common_config and common_config["password"] is not None:
            common_config["password"] = common_config["password"].strip()

    # 检查并读取tiku节
    if config.has_section("tiku"):
        tiku_config = dict(config.items("tiku"))
        # 处理数值类型转换
        for key in ["delay", "cover_rate"]:
            if key in tiku_config:
                tiku_config[key] = float(tiku_config[key])

    # 检查并读取notification节
    if config.has_section("notification"):
        notification_config = dict(config.items("notification"))

    return common_config, tiku_config, notification_config


def build_config_from_args(args):
    """从命令行参数构建配置"""
    common_config = {
        "use_cookies": args.use_cookies,
        "username": args.username,
        "password": args.password,
        "course_list": [item.strip() for item in args.list.split(",") if item.strip()] if args.list else None,
        "speed": args.speed or 1.0,
        "jobs": args.jobs,
        "video_mode": args.video_mode,
        "notopen_action": args.notopen_action or "retry",
        "retry_interval": args.retry_interval or 1.0,
        "add_learning_count": args.add_learning_count,
        "target_count": args.target_count,
        "force_video_time": args.force_video_time,
    }
    return common_config, {}, {}


def init_config():
    """初始化配置"""
    args = parse_args()

    if args.config:
        common_config, tiku_config, notification_config = load_config_from_file(args.config)
        if args.force_video_time:
            common_config["force_video_time"] = True
    else:
        common_config, tiku_config, notification_config = build_config_from_args(args)
    return common_config, tiku_config, notification_config, args.config


def init_chaoxing(common_config, tiku_config, config_path=None):
    """初始化超星实例"""
    username = common_config.get("username", "")
    password = common_config.get("password", "")
    use_cookies = common_config.get("use_cookies", False)
    cookies = common_config.get("cookies", "")

    # 桌面端与网页端可注入 User-Agent；同步环境变量，确保后续新建会话也生效。
    user_agent = str(common_config.get("user_agent", "") or "").strip()
    if user_agent:
        os.environ["CHAOXING_USER_AGENT"] = user_agent
    else:
        os.environ.pop("CHAOXING_USER_AGENT", None)
    session = SessionManager.get_session()
    if user_agent:
        session.headers["User-Agent"] = user_agent
    else:
        from api.config import GlobalConst
        session.headers["User-Agent"] = GlobalConst.HEADERS["User-Agent"]

    # 如果没有提供用户名密码，从命令行获取
    if (not username or not password) and not use_cookies:
        username = input("请输入你的手机号, 按回车确认\n手机号:")
        password = input("请输入你的密码, 按回车确认\n密码:")

    account = Account(username, password)
    if use_cookies and cookies:
        from api.cookies import save_cookies

        cookie_values = {}
        for item in str(cookies).split(";"):
            item = item.strip()
            if "=" in item:
                key, value = item.split("=", 1)
                if key.strip():
                    cookie_values[key.strip()] = value.strip()
        session = SessionManager.get_session()
        session.cookies.clear()
        session.cookies.update(cookie_values)
        save_cookies(session)

    # 设置题库
    tiku = Tiku.get_tiku_from_config(tiku_config, config_path=config_path)  # 载入题库
    tiku.init_tiku()  # 初始化题库

    # 获取查询延迟设置

    # 检查大模型连接（如果使用的是大模型题库）
    if tiku.uses_ai and not tiku.DISABLE:
        check_connection = tiku_config.get('check_llm_connection', 'true').lower() == 'true'
        if check_connection:
            logger.info(f'正在验证大模型配置 ({tiku.name})...')
            if not tiku.check_llm_connection():
                logger.error('大模型连接检查失败；请检查 Endpoint、模型名、API Key 和服务器网络。')
                noninteractive = (
                    os.environ.get('CHAOXING_NONINTERACTIVE', '0') == '1'
                    or not sys.stdin.isatty()
                )
                if noninteractive:
                    logger.warning('检测到后台模式，跳过交互确认并继续运行；答题请求失败时将按题库逻辑处理。')
                else:
                    choice = input('大模型连接检查失败，无法准确答题，是否继续运行？(Y/n): ').strip().lower()
                    # 直接回车默认继续运行
                    if choice not in ('', 'y', 'yes'):
                        raise RuntimeError('用户取消运行')
                    logger.info('用户选择继续运行...')

    query_delay = tiku_config.get("delay", 0)

    # 实例化超星API
    chaoxing = Chaoxing(account=account, tiku=tiku, query_delay=query_delay)
    chaoxing.force_video_time = str_to_bool(common_config.get("force_video_time", False))

    return chaoxing


def process_job(
        chaoxing: Chaoxing,
        course: dict,
        job: dict,
        job_info: dict,
        speed: float,
        replay_all_videos: bool = False,
) -> StudyResult:
    """处理单个任务点"""
    # 视频任务
    if job["type"] == "video":
        logger.trace(f"识别到视频任务, 任务章节: {course['title']} 任务ID: {job['jobid']}")
        video_job = job
        if replay_all_videos:
            video_job = dict(job)
            video_job["playTime"] = 0
            logger.info("全部重看模式：从 0 秒开始观看：{}", video_job.get("name", "未命名视频"))
        media_type = video_job.get("media_type", "Video")
        video_result = chaoxing.study_video(
            course,
            video_job,
            job_info,
            _speed=speed,
            _type=media_type,
            _force_full_playback=replay_all_videos,
        )
        if video_result == StudyResult.ERROR and media_type != "Audio":
            logger.warning("当前任务非视频任务, 正在尝试音频任务解码")
            video_result = chaoxing.study_video(
                course,
                video_job,
                job_info,
                _speed=speed,
                _type="Audio" if media_type == "Video" else "Video",
                _force_full_playback=replay_all_videos,
            )
        if video_result.is_failure():
            logger.warning("任务点未完成：{} · {} · {}", course["title"], job["jobid"], video_result.name)
        return video_result
    # 文档任务
    elif job["type"] == "document":
        logger.trace(f"识别到文档任务, 任务章节: {course['title']} 任务ID: {job['jobid']}")
        return chaoxing.study_document(course, job)
    # 测验任务
    elif job["type"] == "workid":
        logger.trace(f"识别到章节检测任务, 任务章节: {course['title']}")
        return chaoxing.study_work(course, job, job_info)
    # 阅读任务
    elif job["type"] == "read":
        logger.trace(f"识别到阅读任务, 任务章节: {course['title']}")
        return chaoxing.study_read(course, job, job_info)
    # 直播任务
    elif job["type"] == "live":
        logger.trace(f"识别到直播任务, 任务章节: {course['title']} 任务ID: {job['jobid']}")
        try:
            # 准备直播所需参数
            defaults = {
                "userid": chaoxing.get_uid(),
                "clazzId": course.get("clazzId"),
                "knowledgeid": job_info.get("knowledgeid")
            }

            # 创建直播对象
            live = Live(
                attachment=job,
                defaults=defaults,
                course_id=course.get("courseId")
            )

            # 启动直播处理线程
            thread = threading.Thread(
                target=LiveProcessor.run_live,
                args=(live, speed),
                daemon=True
            )
            thread.start()
            thread.join()  # 等待直播处理完成
            return StudyResult.SUCCESS
        except Exception as e:
            logger.error(f"处理直播任务时出错: {str(e)}")
            return StudyResult.ERROR

    logger.error(f"未知任务类型: {job['type']}")
    return StudyResult.ERROR


@dataclass
class ChapterTask:
    index: int
    point: dict[str, Any]
    course: dict[str, Any]
    result: ChapterResult = ChapterResult.PENDING
    tries: int = 0

    def __lt__(self, other):
        """比较两个任务的索引大小，用于优先级队列排序."""
        if not isinstance(other, ChapterTask):
            return NotImplemented
        return self.index < other.index


class JobProcessor:
    def __init__(self, chaoxing: Chaoxing, tasks: list[ChapterTask], config: dict[str, Any]):
        """初始化任务处理器."""
        config["jobs"] = validate_jobs(config.get("jobs", 4))

        self.chaoxing = chaoxing
        self.speed = config["speed"]
        self.replay_all_videos = validate_video_mode(config.get("video_mode", "normal")) == "replay_all"
        self.max_tries = 5
        self.tasks = tasks
        self.failed_tasks: list[ChapterTask] = []
        self.task_queue: PriorityQueue[ChapterTask] = PriorityQueue()
        self.retry_queue: PriorityQueue[ChapterTask] = PriorityQueue()
        self.wait_queue: PriorityQueue[ChapterTask] = PriorityQueue()
        self.threads: list[threading.Thread] = []
        self.worker_num = config["jobs"]
        self.config = config
        self.retry_interval = config.get("retry_interval", 1.0)

    def run(self):
        for task in self.tasks:
            self.task_queue.put(task)

        for i in range(self.worker_num):
            thread = threading.Thread(target=self.worker_thread, daemon=True)
            self.threads.append(thread)
            thread.start()

        threading.Thread(target=self.retry_thread, daemon=True).start()

        self.task_queue.join()
        time.sleep(0.5)
        if hasattr(self.task_queue, "shutdown"):
            self.task_queue.shutdown()

    @log_error
    def worker_thread(self):
        while True:
            try:
                task = self.task_queue.get()
            except ShutDown:
                logger.info("Queue shut down")
                return

            try:
                task.result = process_chapter(
                    self.chaoxing, task.course, task.point, self.speed, self.replay_all_videos,
                )
            except Exception as exc:
                logger.error("章节处理异常 {} - {}: {}: {}", task.course["title"],
                             task.point["title"], type(exc).__name__, exc)
                task.result = ChapterResult.ERROR

            match task.result:
                case ChapterResult.SUCCESS:
                    logger.debug("Task success: {} - {}", task.course["title"], task.point["title"])
                    self.task_queue.task_done()
                    logger.debug(f"unfinished task: {self.task_queue.unfinished_tasks}")

                case ChapterResult.NOT_OPEN:
                    if self.config["notopen_action"] == "continue":
                        logger.warning("章节未开启: {} - {}, 正在跳过", task.course["title"], task.point["title"])
                        self.task_queue.task_done()
                        continue

                    task.tries += 1
                    if task.tries >= self.max_tries:
                        logger.error(
                            "章节未开启: {} - {} 可能由于上一章节的章节检测未完成, 也可能由于该章节因为时效已关闭，"
                            "请手动检查完成并提交再重试。或者在配置中配置(自动跳过关闭章节/开启题库并启用提交)"
                            , task.course["title"], task.point["title"])
                        self.task_queue.task_done()
                        continue

                    # self.wait_queue.put(task)
                    self.retry_queue.put(task)

                case ChapterResult.ERROR:
                    task.tries += 1
                    logger.warning("重试任务 {} - {} ({}/{} 次尝试)", task.course["title"], task.point["title"],
                                   task.tries,
                                   self.max_tries)
                    if task.tries >= self.max_tries:
                        logger.error("任务重试次数达到上限: {} - {}", task.course["title"], task.point["title"])
                        self.failed_tasks.append(task)
                        self.task_queue.task_done()
                        continue
                    self.retry_queue.put(task)

                case _:
                    logger.error("任务 {} 的状态无效 {}", task.result, task.point["title"])
                    self.failed_tasks.append(task)
                    self.task_queue.task_done()

    @log_error
    def retry_thread(self):
        try:
            while True:
                task = self.retry_queue.get()
                self.task_queue.put(task)
                # task_done is not called when a task failed and needs to be retried so if is reinserted into the queue,
                # the task num will increase by one and become more than the real task number
                self.task_queue.task_done()
                time.sleep(self.retry_interval)
        except ShutDown:
            pass


def process_chapter(
        chaoxing: Chaoxing,
        course: dict[str, Any],
        point: dict[str, Any],
        speed: float,
        replay_all_videos: bool = False,
) -> ChapterResult:
    """处理单个章节"""
    logger.info(f'当前章节: {point["title"]}')
    if point.get("has_finished", False):
        logger.info(f'章节：{point["title"]} 目录页显示已完成，正在复核任务卡')

    # 随机等待，避免请求过快
    chaoxing.rate_limiter.limit_rate(random_time=True, random_min=0, random_max=0.2)

    # 获取当前章节的所有任务点
    job_info = None
    jobs, job_info = chaoxing.get_job_list(
        course,
        point,
        include_completed_videos=(
            replay_all_videos or getattr(chaoxing, "force_video_time", False)
        ),
    )

    # 发现未开放章节, 根据配置处理
    if job_info.get("notOpen", False):
        return ChapterResult.NOT_OPEN

    # 已经默认处理空任务，此处不需要判断
    if not jobs:
        pass

    job_results: list[StudyResult] = []
    for job in jobs:
        result = process_job(
            chaoxing,
            course,
            job,
            job_info,
            speed,
            replay_all_videos=replay_all_videos,
        )
        job_results.append(result)

    for result in job_results:
        if result.is_failure():
            return ChapterResult.ERROR

    return ChapterResult.SUCCESS


def process_course(chaoxing: Chaoxing, course: dict[str, Any], config: dict):
    """处理单个课程"""
    logger.info(f"开始学习课程: {course['title']}")

    # 获取当前课程的所有章节
    point_list = chaoxing.get_course_point(
        course["courseId"], course["clazzId"], course["cpi"]
    )

    # 为了支持课程任务回滚, 采用下标方式遍历任务点

    _old_format_sizeof = tqdm.format_sizeof
    tqdm.format_sizeof = format_time

    tasks = []

    for i, point in enumerate(point_list["points"]):
        task = ChapterTask(point=point, index=i, course=course)
        tasks.append(task)
    p = JobProcessor(chaoxing, tasks, config)
    p.run()

    tqdm.format_sizeof = _old_format_sizeof


def filter_courses(all_course, course_list):
    """过滤要学习的课程"""
    if not course_list:
        # 手动输入要学习的课程ID列表
        print("*" * 10 + "课程列表" + "*" * 10)
        for course in all_course:
            print(f"ID: {course['courseId']} 班级ID: {course['clazzId']} 课程名: {course['title']}")
        print("*" * 28)
        print("提示: 同一 courseId 下若存在多个班级, 将分别完成。")
        try:
            course_list = input(
                "请输入想要学习的课程列表,以逗号分隔,例: 2151141,189191,198198\n"
            ).split(",")
        except Exception as e:
            raise InputFormatError("输入格式错误") from e

    course_list = [str(item).strip() for item in course_list if str(item).strip()]
    if any(item.lower() in {"all", "*"} for item in course_list):
        return all_course
    if not course_list:
        raise InputFormatError("未指定要学习的课程，请填写课程 ID 或使用 course_list = all 学习全部课程")

    # 筛选需要学习的课程
    course_task = []
    seen_keys = set()
    for course in all_course:
        key = (str(course["courseId"]), str(course["clazzId"]))
        if key[0] in course_list and key not in seen_keys:
            course_task.append(course)
            seen_keys.add(key)

    if not course_task:
        available = ", ".join(
            f"{course['title']} (ID: {course['courseId']}, 班级: {course['clazzId']})"
            for course in all_course
        )
        raise InputFormatError(
            "指定的 course_list 未匹配任何课程；为避免误学全部课程，请检查课程 ID。"
            + (f" 当前可用课程：{available}" if available else "")
        )

    return course_task


def format_time(num, suffix='', divisor=''):
    total_time = round(num)
    sec = total_time % 60
    mins = (total_time % 3600) // 60
    hrs = total_time // 3600

    if hrs > 0:
        return f"{hrs:02d}:{mins:02d}:{sec:02d}"

    return f"{mins:02d}:{sec:02d}"


def unconfirmed_chapters(chaoxing, course_batches):
    pending = 0
    for course, ids in course_batches:
        refreshed = chaoxing.get_course_point(course["courseId"], course["clazzId"], course["cpi"])
        points = {str(point["id"]): point for point in refreshed["points"]}
        # Missing rows, newly discovered tasks, and locked chapters are not confirmations.
        for point_id in ids | points.keys():
            point = points.get(point_id, {})
            if (not point or point.get("need_unlock") or
                    not (point.get("has_finished") or str(point.get("jobCount")) == "0")):
                pending += 1
                logger.warning("章节未获平台完成确认: {} - {}", course["title"], point.get("title", point_id))
    return pending


def main():
    """主程序入口"""
    result_path = os.environ.get(RESULT_ENV)
    outcome, pending = "failed", 0
    try:
        interactive_runtime_options = should_prompt_runtime_options()
        # 初始化配置
        common_config, tiku_config, notification_config, config_path = init_config()

        # 强制播放按照配置文件调节
        common_config["speed"] = min(2.0, max(1.0, common_config.get("speed", 1.0)))
        common_config["jobs"] = validate_jobs(common_config.get("jobs", 4))
        common_config["video_mode"] = validate_video_mode(common_config.get("video_mode", "normal"))
        common_config["notopen_action"] = common_config.get("notopen_action", "retry")

        # 初始化增加章节学习次数配置
        add_learning_count = str_to_bool(common_config.get("add_learning_count", False))
        target_count = int(common_config.get("target_count", 100))

        # 初始化超星实例
        chaoxing = init_chaoxing(common_config, tiku_config, config_path=config_path)

        # 设置外部通知
        notification = Notification()
        notification.config_set(notification_config)
        notification = notification.get_notification_from_config()
        notification.init_notification()

        # 检查当前登录状态
        _login_state = chaoxing.login(login_with_cookies=common_config.get("use_cookies", False))
        if not _login_state["status"]:
            outcome = "login_failed"
            raise LoginError(_login_state["msg"])

        if interactive_runtime_options:
            prompt_runtime_options(common_config)

        # 获取所有的课程列表
        all_course = chaoxing.get_course_list()

        # 过滤要学习的课程
        try:
            course_task = filter_courses(all_course, common_config.get("course_list"))
        except InputFormatError:
            outcome = "no_courses"
            raise
        if result_path:
            selected = {str(item).strip().lower() for item in common_config.get("course_list") or []}
            if not course_task or (
                not selected.intersection({"all", "*"})
                and selected.difference(str(course["courseId"]) for course in course_task)
            ):
                outcome = "no_courses"
                raise RuntimeError("部分或全部指定课程未读取到，无法确认全部完成")

        # 开始学习
        logger.info(f"课程列表过滤完毕, 当前课程任务数量: {len(course_task)}")

        tasks, course_batches = [], []
        for course in course_task:
            logger.info(f"正在读取课程章节: {course['title']}")
            point_list = chaoxing.get_course_point(
                course["courseId"], course["clazzId"], course["cpi"]
            )
            if result_path:
                if not point_list["points"]:
                    outcome = "no_courses"
                    raise RuntimeError(f"课程未返回章节：{course['title']}")
                course_batches.append((course, {str(point["id"]) for point in point_list["points"]}))
            for i, point in enumerate(point_list["points"]):
                task = ChapterTask(point=point, index=i, course=course)
                tasks.append(task)

        # 全局并发执行所有课程的任务点
        p = JobProcessor(chaoxing, tasks, common_config)
        _old_format_sizeof = tqdm.format_sizeof
        tqdm.format_sizeof = format_time
        try:
            p.run()
        finally:
            tqdm.format_sizeof = _old_format_sizeof

        failed_tasks = getattr(p, "failed_tasks", [])
        if result_path:
            pending = unconfirmed_chapters(chaoxing, course_batches)
            if pending:
                outcome = "incomplete"
                raise RuntimeError(f"仍有 {pending} 个章节未获平台完成确认")
        if failed_tasks:
            raise RuntimeError(
                f"仍有 {len(failed_tasks)} 个章节任务失败或未获平台完成确认，请查看日志后重试。"
            )
        logger.info("所有课程学习任务已完成")
        notification.send("chaoxing : 所有课程学习任务已完成")

        # 刷课完成后，如果开启了增加章节学习次数，则执行
        if add_learning_count:
            logger.info("刷课完成，开始增加章节学习次数...")
            common_config["target_count"] = target_count
            for course in course_task:
                increase_learning_count_for_course(chaoxing, course, common_config)
            logger.info("所有课程章节学习次数增加完成")
            notification.send("chaoxing : 所有课程章节学习次数增加完成")
        outcome = "completed"

    except SystemExit as e:
        if e.code != 0:
            logger.error(f"错误: 程序异常退出, 返回码: {e.code}")
        sys.exit(e.code)
    except KeyboardInterrupt as e:
        outcome = "interrupted"
        logger.error(f"错误: 程序被用户手动中断, {e}")
    except BaseException as e:
        logger.error(f"错误: {type(e).__name__}: {e}")
        logger.debug(traceback.format_exc())
        try:
            notification.send(f"chaoxing : 出现错误 {type(e).__name__}: {e}\n{traceback.format_exc()}")
        except Exception:
            pass  # 如果通知发送失败，忽略异常
        raise
    finally:
        if result_path:
            write_result(result_path, outcome, pending)


def run_cli():
    try:
        main()
    except Exception:
        if not os.environ.get(RESULT_ENV):
            raise
        raise SystemExit(1) from None


if __name__ == "__main__":
    run_cli()
