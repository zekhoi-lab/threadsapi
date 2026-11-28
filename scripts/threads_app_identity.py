import json
import re
import sys
import zipfile
from collections.abc import Callable

LOGIN_ENDPOINT_PATTERN = re.compile(
    rb"bloks/(?:async_action|apps)/(com\.bloks\.www\.[A-Za-z0-9_.\-]*(?:login|two_step|two_factor)[A-Za-z0-9_.\-]*)/"
)
BLOKS_ID_PATTERN = re.compile(r"[0-9a-f]{64}")
BUNDLES_PATH = "assets/bundles.json"
MANIFEST_PATH = "AndroidManifest.xml"
ANDROID_NAMESPACE = "{http://schemas.android.com/apk/res/android}"


class IdentityNotFound(Exception):
    pass


def read_manifest(apk: zipfile.ZipFile) -> dict:
    from androguard.core.axml import AXMLPrinter
    from loguru import logger

    logger.disable("androguard")
    manifest = AXMLPrinter(apk.read(MANIFEST_PATH)).get_xml_obj()
    if manifest is None:
        raise IdentityNotFound("AndroidManifest.xml could not be parsed")
    return {
        "package": manifest.get("package"),
        "version_name": manifest.get(f"{ANDROID_NAMESPACE}versionName"),
        "version_code": manifest.get(f"{ANDROID_NAMESPACE}versionCode"),
    }


def find_values(value, key: str) -> list:
    if isinstance(value, dict):
        found = [value[key]] if key in value else []
        return found + [item for child in value.values() for item in find_values(child, key)]
    if isinstance(value, list):
        return [item for child in value for item in find_values(child, key)]
    return []


def bloks_versioning_id(apk: zipfile.ZipFile) -> str:
    if BUNDLES_PATH not in apk.namelist():
        raise IdentityNotFound(f"{BUNDLES_PATH} is missing; pass the base APK, not a config split")
    values = {value for value in find_values(json.loads(apk.read(BUNDLES_PATH)), "bloks_versioning_id")}
    hashes = {value for value in values if isinstance(value, str) and BLOKS_ID_PATTERN.fullmatch(value)}
    if len(hashes) != 1 or len(values) != 1:
        raise IdentityNotFound(f"expected exactly one 64-hex bloks_versioning_id, found {sorted(map(str, values))}")
    return hashes.pop()


def login_endpoints(apk: zipfile.ZipFile) -> list[str]:
    endpoints = set()
    for name in apk.namelist():
        if re.fullmatch(r"classes\d*\.dex", name):
            endpoints.update(match.decode() for match in LOGIN_ENDPOINT_PATTERN.findall(apk.read(name)))
    return sorted(endpoints)


def extract(apk_path: str, manifest_reader: Callable[[zipfile.ZipFile], dict] = read_manifest) -> dict:
    with zipfile.ZipFile(apk_path) as apk:
        names = apk.namelist()
        if MANIFEST_PATH not in names:
            inner = sorted(name for name in names if name.endswith(".apk"))
            hint = f"; this looks like a bundle, pass the base APK inside it ({', '.join(inner[:3])})" if inner else ""
            raise IdentityNotFound(f"{MANIFEST_PATH} is missing{hint}")
        return {
            **manifest_reader(apk),
            "bloks_versioning_id": bloks_versioning_id(apk),
            "login_endpoints": login_endpoints(apk),
        }


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: python scripts/threads_app_identity.py <threads-base.apk>")
    try:
        identity = extract(sys.argv[1])
    except IdentityNotFound as error:
        sys.exit(f"error: {error}")
    if not identity["login_endpoints"]:
        print("warning: no bloks login endpoints found in classes*.dex; the code may be packed elsewhere", file=sys.stderr)
    print(json.dumps(identity, indent=2))
