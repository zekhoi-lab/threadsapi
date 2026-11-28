import json
import re
import sys
import zipfile
from collections.abc import Callable

LOGIN_ENDPOINT_PATTERN = re.compile(rb"https://i\.instagram\.com/api/v1/bloks/async_action/[A-Za-z0-9_.]*login[A-Za-z0-9_.]*/")
BUNDLES_PATH = "assets/bundles.json"
ANDROID_NAMESPACE = "{http://schemas.android.com/apk/res/android}"


def read_manifest(apk: zipfile.ZipFile) -> dict:
    from androguard.core.axml import AXMLPrinter
    from loguru import logger

    logger.remove()
    manifest = AXMLPrinter(apk.read("AndroidManifest.xml")).get_xml_obj()
    return {
        "package": manifest.get("package"),
        "version_name": manifest.get(f"{ANDROID_NAMESPACE}versionName"),
        "version_code": manifest.get(f"{ANDROID_NAMESPACE}versionCode"),
    }


def find_key(value, key: str):
    if isinstance(value, dict):
        if key in value:
            return value[key]
        children = value.values()
    elif isinstance(value, list):
        children = value
    else:
        return None
    for child in children:
        found = find_key(child, key)
        if found is not None:
            return found
    return None


def bloks_versioning_id(apk: zipfile.ZipFile) -> str | None:
    if BUNDLES_PATH not in apk.namelist():
        return None
    return find_key(json.loads(apk.read(BUNDLES_PATH)), "bloks_versioning_id")


def login_endpoints(apk: zipfile.ZipFile) -> list[str]:
    endpoints = set()
    for name in apk.namelist():
        if re.fullmatch(r"classes\d*\.dex", name):
            endpoints.update(match.decode() for match in LOGIN_ENDPOINT_PATTERN.findall(apk.read(name)))
    return sorted(endpoints)


def extract(apk_path: str, manifest_reader: Callable[[zipfile.ZipFile], dict] = read_manifest) -> dict:
    with zipfile.ZipFile(apk_path) as apk:
        return {
            **manifest_reader(apk),
            "bloks_versioning_id": bloks_versioning_id(apk),
            "login_endpoints": login_endpoints(apk),
        }


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: python scripts/threads_app_identity.py <threads.apk>")
    print(json.dumps(extract(sys.argv[1]), indent=2))
