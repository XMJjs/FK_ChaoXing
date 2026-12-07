"""Release identity and usage notices shared by both editions."""
from pathlib import Path


VERSION = (Path(__file__).resolve().parent.parent / "VERSION").read_text(encoding="utf-8").strip()
BUILD_NUMBER = int((Path(__file__).resolve().parent.parent / "BUILD_NUMBER").read_text(encoding="ascii"))
MAINTAINER = "XMJjs"
REPOSITORY = "https://github.com/XMJjs/FK_ChaoXing"
UPSTREAM = "https://github.com/Samueli924/chaoxing"
HOMEWORK_NOTICE = "测试功能可能漏答或误答。建议先做解析自检，再使用「仅保存」并逐题复核；覆盖率不代表正确率。"
SUBMIT_WARNING = "提交可能记录成绩，且不一定能撤回。请确认答案和提交范围，使用后果由使用者自行承担。"
USAGE_NOTICES = (
    "本项目为非官方开源软件，与超星及学校无隶属关系。仅在获得授权的账号和课程中使用，遵守平台规则、学校规定及学术诚信要求。",
    "软件按现状提供，作者及贡献者不保证功能始终可用，也不保证答案正确、保存成功或平台计入成绩。请自行核实操作与结果。",
    "启用 AI 可能将题干、选项和图片发送给所选服务并产生费用。请勿上传未经授权的资料，不要公开密码、Cookie 或 API Key。",
    "使用及其后果由使用者自行承担，包括误答、错误提交、成绩变化、账号限制、数据损失或第三方费用。",
)
