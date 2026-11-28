import importlib.util
import json
import zipfile
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "threads_app_identity.py"
spec = importlib.util.spec_from_file_location("threads_app_identity", SCRIPT)
threads_app_identity = importlib.util.module_from_spec(spec)
spec.loader.exec_module(threads_app_identity)

BLOKS_ID = "65a59e2caacc75714a71ee9ad57d9b53a93954f3a4ceca3b5329e72b58fc3cf9"
OTHER_BLOKS_ID = "0bc46a03e177bfc9bc8d611918815acf248fa9c77754d807d6a5951dc9ce9432"
SEND_LOGIN = b"https://i.instagram.com/api/v1/bloks/async_action/com.bloks.www.bloks.caa.login.async.send_login_request/"
PROCESS_CLIENT_DATA = b"bloks/apps/com.bloks.www.bloks.caa.login.process_client_data_and_redirect/"
TWO_STEP = b"bloks/async_action/com.bloks.www.two_step_verification.verify_code.async/"


def write_apk(tmp_path, entries: dict) -> str:
    path = tmp_path / "threads.apk"
    with zipfile.ZipFile(path, "w") as apk:
        for name, content in entries.items():
            apk.writestr(name, content)
    return str(path)


def base_apk(tmp_path, bundles: dict) -> str:
    return write_apk(tmp_path, {
        "AndroidManifest.xml": b"binary",
        "classes.dex": b"\x00junk" + SEND_LOGIN + b"\x00bloks/async_action/com.bloks.www.feed.refresh/\x00" + PROCESS_CLIENT_DATA,
        "classes2.dex": b"\x00" + SEND_LOGIN + b"\x00" + TWO_STEP,
        "assets/strings.txt": b"bloks/async_action/com.bloks.www.caa.login.not_in_dex/",
        "assets/bundles.json": json.dumps(bundles),
    })


def manifest_stub(apk):
    return {}


def test_extract_reads_the_bloks_id_and_login_endpoints_from_dex_only(tmp_path):
    identity = threads_app_identity.extract(
        base_apk(tmp_path, {"bundles": [{"name": "instagram_for_android"}], "bloks_versioning_id": BLOKS_ID}),
        manifest_reader=manifest_stub,
    )

    assert identity == {
        "bloks_versioning_id": BLOKS_ID,
        "login_endpoints": [
            "com.bloks.www.bloks.caa.login.async.send_login_request",
            "com.bloks.www.bloks.caa.login.process_client_data_and_redirect",
            "com.bloks.www.two_step_verification.verify_code.async",
        ],
    }


def test_extract_finds_a_nested_bloks_id(tmp_path):
    identity = threads_app_identity.extract(base_apk(tmp_path, {"meta": {"bloks_versioning_id": BLOKS_ID}}), manifest_reader=manifest_stub)

    assert identity["bloks_versioning_id"] == BLOKS_ID


@pytest.mark.parametrize(
    "bundles",
    [
        {"a": {"bloks_versioning_id": BLOKS_ID}, "b": {"bloks_versioning_id": OTHER_BLOKS_ID}},
        {"bloks_versioning_id": "not-a-hash"},
        {"bundles": []},
    ],
    ids=["two_different_ids", "not_a_hash", "missing_key"],
)
def test_extract_refuses_an_ambiguous_or_missing_bloks_id(tmp_path, bundles):
    with pytest.raises(threads_app_identity.IdentityNotFound):
        threads_app_identity.extract(base_apk(tmp_path, bundles), manifest_reader=manifest_stub)


@pytest.mark.parametrize(
    ("entries", "message_part"),
    [
        ({"base.apk": b"zip", "split_config.arm64_v8a.apk": b"zip"}, "pass the base APK inside it"),
        ({"AndroidManifest.xml": b"binary", "classes.dex": b""}, "config split"),
    ],
    ids=["bundle_instead_of_apk", "config_split_without_bundles"],
)
def test_extract_explains_wrong_inputs(tmp_path, entries, message_part):
    with pytest.raises(threads_app_identity.IdentityNotFound) as error_info:
        threads_app_identity.extract(write_apk(tmp_path, entries), manifest_reader=manifest_stub)

    assert message_part in str(error_info.value)
