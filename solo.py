import configparser
import json
import os
import shutil
import sys
from pathlib import Path


def check_ai(config_path, output_path=None):
    from api.ai_setup import CUSTOM_PROVIDERS, effective_answer_config, provider_names
    from api.answer import Tiku
    from solo_ai import TIKU_DEFAULTS, validate_ai_config

    def finish(code, message):
        payload = {"ok": code == 0, "message": message}
        if output_path:
            Path(output_path).write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        else:
            print(json.dumps(payload, ensure_ascii=False))
        return code

    try:
        config = configparser.ConfigParser(interpolation=None)
        if not config.read(config_path, encoding="utf-8"):
            return finish(2, "找不到配置文件，请先保存配置。")
        values = {**TIKU_DEFAULTS, **dict(config.items("tiku"))} if config.has_section("tiku") else dict(TIKU_DEFAULTS)
        if not CUSTOM_PROVIDERS.keys() & set(provider_names(effective_answer_config(values)["provider"])):
            return finish(2, "请在 AI 答题页选择 DeepSeek 或其他 AI 接入。")
        validate_ai_config(values)
    except ValueError as exc:
        return finish(2, str(exc))
    except (OSError, configparser.Error):
        return finish(2, "无法读取 AI 配置，请检查配置文件后重新保存。")
    try:
        tiku = Tiku.get_tiku_from_config(values, config_path=str(config_path))
        tiku.init_tiku()
        if tiku.check_llm_connection():
            return finish(0, "AI 连接测试通过，服务已返回内容；这不代表题目答案一定正确。")
        return finish(1, "AI 服务未通过连接测试。请检查接口地址、API Key、模型权限、余额及网络，然后重试。")
    except Exception:
        # Do not echo provider exceptions: their URLs or headers may contain credentials.
        return finish(1, "AI 测试失败。请检查配置和网络；为保护密钥，未显示底层响应内容。")


def list_courses(config_path, output_path=None):
    from api.base import Account, Chaoxing, SessionManager
    from api.config import GlobalConst
    from api.cookies import save_cookies

    def finish(code, courses=None, error=None):
        if output_path:
            Path(output_path).write_text(
                json.dumps(
                    {"courses": courses, "error": error},
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
        elif courses is not None:
            print("COURSES_JSON:" + json.dumps(courses, ensure_ascii=False))
        elif error:
            print(error, file=sys.stderr)
        return code

    config = configparser.ConfigParser(interpolation=None)
    if not config.read(config_path, encoding="utf-8") or not config.has_section("common"):
        return finish(2, error="配置文件缺少 [common] 登录配置。")

    common = config["common"]
    username = common.get("username", "").strip()
    password = common.get("password", "").strip()
    use_cookies = common.getboolean("use_cookies", fallback=False)
    cookies_text = common.get("cookies", "").strip()
    if not use_cookies and (not username or not password):
        return finish(2, error="请填写账号和密码，或启用 Cookie 登录。")

    GlobalConst.COOKIES_PATH = str(Path(config_path).resolve().parent / "cookies.txt")
    SessionManager._instance = None
    session = SessionManager.get_session()
    if use_cookies and cookies_text:
        session.cookies.clear()
        session.cookies.update(_parse_cookies(cookies_text))
        save_cookies(session)

    client = Chaoxing(account=Account(username, password))
    try:
        result = client.login(login_with_cookies=use_cookies)
    except Exception as exc:
        return finish(1, error=f"登录请求失败：{type(exc).__name__}: {exc}")
    if not result.get("status"):
        return finish(1, error=f"登录失败：{result.get('msg', '未知错误')}")

    try:
        courses = client.get_course_list()
    except Exception as exc:
        return finish(1, error=f"读取课程失败：{type(exc).__name__}: {exc}")
    return finish(0, courses=courses)


def _parse_cookies(value):
    cookies = {}
    for item in value.split(";"):
        item = item.strip()
        if "=" in item:
            key, cookie_value = item.split("=", 1)
            if key.strip():
                cookies[key.strip()] = cookie_value.strip()
    return cookies


def main():
    if "--solo-install-staged" in sys.argv:
        from solo_update import apply_staged

        raise SystemExit(apply_staged())
    app_dir = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
    os.chdir(app_dir)

    if "--solo-log" in sys.argv:
        index = sys.argv.index("--solo-log")
        log_path = sys.argv[index + 1]
        del sys.argv[index:index + 2]
        stream = open(log_path, "w", encoding="utf-8", buffering=1)
        sys.stdout = sys.stderr = stream
        if "--solo-worker" in sys.argv:
            from api.task_result import RESULT_ENV
            os.environ[RESULT_ENV] = str(Path(log_path).with_suffix(".result.json"))
    if any(flag in sys.argv for flag in (
            "--solo-worker", "--solo-courses", "--solo-ai-check", "--solo-homework", "--solo-ulearning")):
        os.environ["CHAOXING_NONINTERACTIVE"] = "1"
        if sys.stdout is None:
            sys.stdout = open(os.devnull, "w", encoding="utf-8")
        if sys.stderr is None:
            sys.stderr = open(os.devnull, "w", encoding="utf-8")
        if sys.stdin is None:
            sys.stdin = open(os.devnull, "r", encoding="utf-8")

    if "--solo-courses" in sys.argv or "--solo-ai-check" in sys.argv or "--solo-homework" in sys.argv:
        ai_mode = "--solo-ai-check" in sys.argv
        homework_mode = "--solo-homework" in sys.argv
        for flag in ("--solo-ai-check", "--solo-courses", "--solo-homework"):
            if flag in sys.argv:
                sys.argv.remove(flag)
        if "-c" in sys.argv:
            config_path = Path(sys.argv[sys.argv.index("-c") + 1])
        elif "--config" in sys.argv:
            config_path = Path(sys.argv[sys.argv.index("--config") + 1])
        else:
            config_path = app_dir / "config.ini"
        if homework_mode:
            # 作业自动答题：参数原样转交 homework_cli（list / answer / dump）
            import homework_cli

            raise SystemExit(homework_cli.main(sys.argv[1:]))
        output_path = None
        output_flag = "--ai-output" if ai_mode else "--courses-output"
        if output_flag in sys.argv:
            output_path = Path(sys.argv[sys.argv.index(output_flag) + 1])
        action = check_ai if ai_mode else list_courses
        raise SystemExit(action(config_path, output_path))

    if "--solo-ulearning" in sys.argv:
        index = sys.argv.index("--solo-ulearning")
        del sys.argv[index]
        from ulearning.service import main as ulearning_main

        # -c 交给 ulearning.service 读取 [tiku] 段, 用于缺失答案时的 AI 兜底
        raise SystemExit(ulearning_main(sys.argv[1:]))

    if "--solo-worker" in sys.argv:
        sys.argv.remove("--solo-worker")
        import main as cli
        cli.run_cli()
        return

    if "-h" in sys.argv or "--help" in sys.argv:
        import main as cli
        cli.main()
        return

    config_path = app_dir / "config.ini"
    if not config_path.exists():
        bundled = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
        shutil.copyfile(bundled / "solo_config_template.ini", config_path)

    if "-c" not in sys.argv and "--config" not in sys.argv:
        sys.argv[1:1] = ["-c", str(config_path)]

    from solo_gui import launch
    launch(app_dir, config_path)


if __name__ == "__main__":
    main()
