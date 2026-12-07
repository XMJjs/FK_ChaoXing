import hashlib
import io
import unittest

import httpx

from api import updates


class UpdateTests(unittest.TestCase):
    def setUp(self):
        self.data = b"verified payload"
        self.asset = updates.ReleaseAsset(
            "v" + updates.VERSION, updates.BUILD_NUMBER + 1, "ChaoxingSolo.exe",
            len(self.data), hashlib.sha256(self.data).hexdigest(),
        )

    def test_same_tag_newer_build_is_available(self):
        for edition, prefix, name in (
            ("windows", "", self.asset.name),
            ("windows", "Windows EXE / ", self.asset.name),
            ("web", "Web ZIP / ", f"chaoxing-webui-{self.asset.tag}.zip"),
        ):
            with self.subTest(edition=edition, prefix=prefix):
                transport = httpx.MockTransport(lambda r: httpx.Response(200, json={
                    "tag_name": self.asset.tag, "assets": [{
                        "name": name, "state": "uploaded", "label": f"{prefix}Build {self.asset.build}",
                        "size": self.asset.size, "digest": f"sha256:{self.asset.sha256}",
                    }],
                }))
                asset = updates.check_update(edition, transport=transport)
                self.assertEqual(asset.build, self.asset.build)
                self.assertEqual(asset.name, name)
                self.assertTrue(asset.available)

    def test_bad_mirror_bytes_fall_back_to_github(self):
        def respond(request):
            if request.url.host == "ghfast.top":
                return httpx.Response(200, content=b"x" * self.asset.size)
            return httpx.Response(200, content=self.data)

        output = io.BytesIO()
        self.assertEqual(updates.download_update(self.asset, output, transport=httpx.MockTransport(respond)), "GitHub")
        self.assertEqual(output.read(), self.data)

    def test_untrusted_redirect_blocked_before_request(self):
        hosts = []

        def respond(request):
            hosts.append(request.url.host)
            return httpx.Response(302, headers={"Location": "https://127.0.0.1/private"})

        output = io.BytesIO(b"previous")
        with self.assertRaises(updates.UpdateError):
            updates.download_update(self.asset, output, transport=httpx.MockTransport(respond))
        self.assertEqual(hosts, ["ghfast.top", "github.com"])
        self.assertEqual(output.getvalue(), b"")
