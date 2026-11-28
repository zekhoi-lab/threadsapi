import importlib.util
import json
import zipfile
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "threads_app_identity.py"
spec = importlib.util.spec_from_file_location("threads_app_identity", SCRIPT)
threads_app_identity = importlib.util.module_from_spec(spec)
spec.loader.exec_module(threads_app_identity)

BLOKS_ID = "65a59e2caacc75714a71ee9ad57d9b53a93954f3a4ceca3b5329e72b58fc3cf9"
LOGIN_URL = b"https://i.instagram.com/api/v1/bloks/async_action/com.bloks.www.bloks.caa.login.async.send_login_request/"


def fake_apk(tmp_path, bundles: dict | None) -> str:
    path = tmp_path / "threads.apk"
    with zipfile.ZipFile(path, "w") as apk:
        apk.writestr("AndroidManifest.xml", b"binary")
        apk.writestr("classes.dex", b"\x00junk" + LOGIN_URL + b"\x00https://i.instagram.com/api/v1/bloks/async_action/com.bloks.www.other/\x00")
        apk.writestr("classes2.dex", b"\x00" + LOGIN_URL + b"\x00")
        if bundles is not None:
            apk.writestr("assets/bundles.json", json.dumps(bundles))
    return str(path)


def manifest_stub(apk):
    return {"package": "com.instagram.barcelona", "version_name": "458.0.0.0.109", "version_code": "512807025"}


def test_extract_reads_the_identity_from_the_apk(tmp_path):
    bundles = {"bundles": [{"name": "instagram_for_android"}], "bloks_versioning_id": BLOKS_ID, "signature": "x"}

    identity = threads_app_identity.extract(fake_apk(tmp_path, bundles), manifest_reader=manifest_stub)

    assert identity == {
        "package": "com.instagram.barcelona",
        "version_name": "458.0.0.0.109",
        "version_code": "512807025",
        "bloks_versioning_id": BLOKS_ID,
        "login_endpoints": [LOGIN_URL.decode()],
    }


def test_extract_finds_a_nested_bloks_id_and_tolerates_a_missing_bundles_file(tmp_path):
    nested = threads_app_identity.extract(fake_apk(tmp_path, {"meta": {"bloks_versioning_id": BLOKS_ID}}), manifest_reader=manifest_stub)
    (tmp_path / "threads.apk").unlink()
    missing = threads_app_identity.extract(fake_apk(tmp_path, None), manifest_reader=manifest_stub)

    assert nested["bloks_versioning_id"] == BLOKS_ID
    assert missing["bloks_versioning_id"] is None
