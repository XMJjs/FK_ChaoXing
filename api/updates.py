"""Download release assets only after verifying GitHub's size and digest."""
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
import ssl
import time
from tempfile import NamedTemporaryFile

import httpx

from .project_info import BUILD_NUMBER, REPOSITORY, VERSION


API = "https://api.github.com/repos/XMJjs/FK_ChaoXing/releases/latest"
MIRROR = "https://ghfast.top/"
GITHUB_HOSTS = {"github.com", "release-assets.githubusercontent.com", "objects.githubusercontent.com"}
MAX_SIZE = 256 * 1024 * 1024
MAX_NOTES = 24000


class UpdateError(RuntimeError):
    pass


@dataclass(frozen=True)
class ReleaseAsset:
    tag: str
    build: int
    name: str
    size: int
    sha256: str
    notes: str = ""

    @property
    def url(self):
        return f"{REPOSITORY}/releases/download/{self.tag}/{self.name}"

    @property
    def available(self):
        def key(version, build):
            return (*map(int, version.removeprefix("v").split(".")), build)
        return key(self.tag, self.build) > key(VERSION, BUILD_NUMBER)


def check_update(edition, *, transport=None):
    if edition not in {"web", "windows"}:
        raise ValueError("Unknown edition")
    try:
        with httpx.Client(timeout=8, transport=transport, verify=ssl.create_default_context()) as client:
            response = client.get(API, headers={"Accept": "application/vnd.github+json"})
            response.raise_for_status()
            release = response.json()
        tag = release["tag_name"]
        if not re.fullmatch(r"v[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}", tag):
            raise ValueError
        if release.get("draft") or release.get("prerelease"):
            raise ValueError
        name = f"chaoxing-webui-{tag}.zip" if edition == "web" else "ChaoxingSolo.exe"
        asset = next(item for item in release["assets"] if item["name"] == name and item["state"] == "uploaded")
        label = re.fullmatch(r"(?:Web ZIP / |Windows EXE / )?Build ([1-9][0-9]{0,8})", asset.get("label") or "")
        size = asset["size"]
        digest = re.fullmatch(r"sha256:([a-f0-9]{64})", asset.get("digest") or "")
        if not digest or type(size) is not int or not 0 < size <= MAX_SIZE:
            raise ValueError
        notes = release.get("body") or ""
        return ReleaseAsset(tag, int(label[1]) if label else 1, name, size, digest[1],
                            notes[:MAX_NOTES] if isinstance(notes, str) else "")
    except (httpx.HTTPError, ValueError, TypeError, AttributeError, KeyError, StopIteration) as exc:
        raise UpdateError("无法从 GitHub 读取可校验的发布信息，请稍后重试。") from exc


def _download(client, url, hosts, asset, output):
    deadline = time.monotonic() + 180
    for _ in range(5):
        url = httpx.URL(url)
        if url.scheme != "https" or url.host not in hosts or url.port not in {443, None} or url.userinfo:
            raise UpdateError("下载地址不受信任")
        with client.stream("GET", url, headers={"Accept-Encoding": "identity"}) as response:
            if response.status_code in {301, 302, 303, 307, 308}:
                url = url.join(response.headers.get("Location", ""))
                continue
            response.raise_for_status()
            digest, size = hashlib.sha256(), 0
            for data in response.iter_bytes(64 * 1024):
                size += len(data)
                if size > asset.size or time.monotonic() > deadline:
                    raise UpdateError("下载超时或文件超过发布大小")
                digest.update(data)
                output.write(data)
            if size != asset.size or digest.hexdigest() != asset.sha256:
                raise UpdateError("发布文件校验失败")
            output.seek(0)
            return
    raise UpdateError("重定向次数过多")


def download_update(asset, output, *, transport=None, mirror=True):
    routes = [("GitHub", asset.url, GITHUB_HOSTS)]
    if mirror:
        routes.insert(0, ("ghfast.top", MIRROR + asset.url + f"?build={asset.build}", GITHUB_HOSTS | {"ghfast.top"}))
    with httpx.Client(timeout=httpx.Timeout(45, connect=8), transport=transport,
                      verify=ssl.create_default_context()) as client:
        for label, url, hosts in routes:
            output.seek(0)
            output.truncate(0)
            try:
                _download(client, url, hosts, asset, output)
                return label
            except (UpdateError, httpx.HTTPError, httpx.InvalidURL):
                continue
    output.seek(0)
    output.truncate(0)
    raise UpdateError("未能下载并校验更新，请稍后重试。")


def verify_file(path, size, sha256):
    with Path(path).open("rb") as handle:
        return Path(path).stat().st_size == size and hashlib.file_digest(handle, "sha256").hexdigest() == sha256


def write_json(path, data):
    path = Path(path)
    temp = None
    try:
        with NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False) as output:
            temp = Path(output.name)
            json.dump(data, output, ensure_ascii=False)
        temp.replace(path)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


def read_json(path):
    try:
        with Path(path).open(encoding="utf-8") as handle:
            data = json.loads(handle.read(200000))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}
