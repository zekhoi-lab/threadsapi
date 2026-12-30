import asyncio
import base64
import binascii
import hashlib
import json
import logging
import random
import os
import re
import shutil
import subprocess
import tempfile
import time
import uuid
from collections.abc import Awaitable, Callable
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Union

import requests
from Cryptodome.PublicKey import ECC
from curl_cffi.requests import exceptions as curl_exceptions
from instagrapi import Client, config as instagrapi_config
from instagrapi.exceptions import (
    AccountSuspended,
    ClientConnectionError,
    ClientIncompleteReadError,
    ClientRequestTimeout,
    BadCredentials,
    BadPassword,
    ChallengeRequired,
    ClientError,
    ClientGraphqlError,
    ClientLoginRequired,
    ClientThrottledError,
    FeedbackRequired,
    LoginRequired,
    PleaseWaitFewMinutes,
    RateLimitError,
    SentryBlock,
    TwoFactorRequired,
    UserNotFound,
    VideoNotUpload,
)
from instagrapi.utils.video import read_video_metadata_with_fallback

from threads_api import reasons
from threads_api.mobile.errors import (
    ThreadsMobileAccountBlocked,
    ThreadsMobileActionFailed,
    ThreadsMobileLoginFailed,
    ThreadsMobileSessionRejected,
)
from threads_api.web.client import REQUEST_TIMEOUT_SECONDS, THREADS_WEB_BASE_URL, media_id_from_post_url
from threads_api.web.errors import ThreadsWebActionFailed

logger = logging.getLogger("threads_api.mobile")

THREADS_APP_ID = "3419628305025917"
THREADS_APP = {
    "app_version": "458.0.0.0.109",
    "version_code": "512807025",
    "bloks_versioning_id": "65a59e2caacc75714a71ee9ad57d9b53a93954f3a4ceca3b5329e72b58fc3cf9",
}
THREADS_LOCALE = "id_ID"
THREADS_COUNTRY = "ID"
THREADS_COUNTRY_CODE = 62
THREADS_TIMEZONE_OFFSET_SECONDS = 7 * 3600
MAXIMUM_POST_MEDIA = 20
POST_IMAGE_SUFFIXES = (".jpg", ".jpeg", ".png", ".webp")
POST_VIDEO_SUFFIXES = (".mp4",)
VIDEO_COVER_TIMEOUT_SECONDS = 60
TRANSCODE_PENDING_MARKER = "transcode not finished"
TRANSCODE_WAIT_SECONDS = (8.0, 12.0)
TRANSCODE_MAXIMUM_ATTEMPTS = 10
TIMELINE_DATA = {"pagination_source": "text_post_feed_threads", "reason": "cold_start_fetch"}
NOTIFICATIONS_PARAMS = {"feed_type": "all", "mark_as_seen": "false", "timezone_offset": str(THREADS_TIMEZONE_OFFSET_SECONDS)}
VIEW_PAUSE_SECONDS = (4.0, 9.0)
REPLY_THINK_PAUSE_SECONDS = (6.0, 12.0)
TYPING_SECONDS_PER_CHARACTER = (0.12, 0.25)
TYPING_PAUSE_LIMIT_SECONDS = 40.0
ACCOUNT_BLOCK_ERRORS = (ChallengeRequired, FeedbackRequired, AccountSuspended, SentryBlock)
LOGIN_CREDENTIAL_ERRORS = (BadPassword, BadCredentials, UserNotFound)
SESSION_ERRORS = (LoginRequired, ClientLoginRequired)
THROTTLE_ERRORS = (PleaseWaitFewMinutes, RateLimitError, ClientThrottledError)
CAA_FALLBACK_MARKER = "CAA_LOGIN_FALLBACK:"
CAA_FALLBACK_PATTERN = re.compile(r"CAA_LOGIN_FALLBACK:([A-Za-z0-9_]+)")
USDID_REGISTRATION_PATH = "usdid_registration"
DEVICE_IDENTITY_VERSION = 1
P256_ORDER = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551
TWO_FACTOR_NO_LOGIN_PAYLOAD = "did not include an embedded login payload"
NETWORK_ERRORS = (ClientConnectionError, ClientRequestTimeout, ClientIncompleteReadError)
TRANSPORT_NETWORK_ERRORS = (
    requests.exceptions.Timeout,
    requests.exceptions.ConnectionError,
    curl_exceptions.Timeout,
    curl_exceptions.ConnectionError,
    curl_exceptions.ProxyError,
)
ACTION_REFUSED_MARKERS = ("you cannot like", "you can't like", "cannot repost", "can't repost", "anda tidak dapat")


def block_reason(error: Exception) -> str:
    if isinstance(error, AccountSuspended):
        return reasons.SUSPENDED
    if isinstance(error, FeedbackRequired):
        return reasons.FEEDBACK_REQUIRED
    return reasons.CHECKPOINT


def caa_fallback_kind(error: Exception) -> Optional[str]:
    outcome = json.dumps(getattr(error, "caa_initial_outcome", None) or {}, default=str)
    if CAA_FALLBACK_MARKER not in outcome:
        return None
    match = CAA_FALLBACK_PATTERN.search(outcome)
    return match.group(1) if match else "unknown"


def is_usdid_registration_failure(error: Exception) -> bool:
    return isinstance(error, ClientGraphqlError) and USDID_REGISTRATION_PATH in str(error)


def client_error_reason(error: Exception) -> str:
    if isinstance(error, THROTTLE_ERRORS):
        return reasons.RATE_LIMITED
    if isinstance(error, NETWORK_ERRORS):
        return reasons.NETWORK
    return reasons.ACTION_FAILED


def optional_bool(value: object) -> Optional[bool]:
    return value if isinstance(value, bool) else None


def parse_post(post: dict) -> Optional[dict]:
    code = post.get("code")
    if not code:
        return None
    user = post.get("user") or {}
    username = user.get("username") or ""
    return {
        "post_url": f"{THREADS_WEB_BASE_URL}/@{username}/post/{code}",
        "code": code,
        "media_id": str(post.get("pk") or ""),
        "username": username,
        "user_id": str(user.get("pk") or ""),
        "has_liked": optional_bool(post.get("has_liked")),
        "following": optional_bool((user.get("friendship_status") or {}).get("following")),
    }


def posts_from_threads(threads: Optional[list]) -> list:
    posts = []
    for thread in threads or []:
        thread = thread.get("text_post_app_thread") or thread
        thread_items = thread.get("thread_items")
        if not thread_items and thread.get("post"):
            thread_items = [thread]
        for thread_item in thread_items or []:
            post = parse_post(thread_item.get("post") or {})
            if post:
                posts.append(post)
    return posts


def target_post(result: dict, media_id: str) -> dict:
    for item in (result.get("containing_thread") or {}).get("thread_items") or []:
        post = item.get("post") or {}
        if str(post.get("pk") or "") == media_id or str(post.get("id") or "").startswith(f"{media_id}_"):
            return post
    raise ThreadsMobileActionFailed("post state response does not contain the target post")


def post_media(media_paths: Sequence[str]) -> list:
    media = [Path(media_path) for media_path in media_paths]
    if len(media) > MAXIMUM_POST_MEDIA:
        raise ThreadsMobileActionFailed(f"a post takes at most {MAXIMUM_POST_MEDIA} images or videos")
    for item in media:
        if item.suffix.lower() not in POST_IMAGE_SUFFIXES + POST_VIDEO_SUFFIXES:
            raise ThreadsMobileActionFailed(f"unsupported media type {item.suffix or '(none)'}: use JPEG, PNG, WebP or MP4")
        if not item.is_file():
            raise ThreadsMobileActionFailed("media file not found")
    return media


def is_video(media: Path) -> bool:
    return media.suffix.lower() in POST_VIDEO_SUFFIXES


def video_cover(video: Path, directory: str) -> Path:
    ffmpeg = os.environ.get("FFMPEG_PATH") or shutil.which("ffmpeg")
    if not ffmpeg:
        raise ThreadsMobileActionFailed("ffmpeg is needed to make a video cover")
    cover = Path(directory) / f"{video.stem}.cover.jpg"
    try:
        subprocess.run(
            [ffmpeg, "-y", "-loglevel", "error", "-i", str(video), "-frames:v", "1", str(cover)],
            check=True,
            capture_output=True,
            timeout=VIDEO_COVER_TIMEOUT_SECONDS,
        )
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
        raise ThreadsMobileActionFailed("could not read a cover frame from the video") from error
    if not cover.is_file():
        raise ThreadsMobileActionFailed("could not read a cover frame from the video")
    return cover


def transcode_pending(error: Exception) -> bool:
    return TRANSCODE_PENDING_MARKER in str(error.__cause__ or error).lower()


@dataclass(frozen=True)
class ThreadsMobileResult:
    output: Union[str, bool]
    detail: dict


class ThreadsInstagrapiClient(Client):
    with_challenge_flow = False

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.disable_automatic_retries()
        self.send_session_request = self.private.request
        self.private.request = self.private_session_request

    def private_session_request(self, method, url, **kwargs):
        if kwargs.get("timeout") is None and getattr(self, "inside_private_request", False):
            kwargs["timeout"] = REQUEST_TIMEOUT_SECONDS
        return self.send_session_request(method, url, **kwargs)

    def set_settings(self, settings, *args, **kwargs):
        result = super().set_settings(settings, *args, **kwargs)
        self.disable_automatic_retries()
        return result

    def disable_automatic_retries(self) -> None:
        self.with_challenge_flow = False
        self.session_retry_total = 0
        self._configure_private_session_retry()

    def private_request(self, endpoint, *args, **kwargs):
        previous_inside = getattr(self, "inside_private_request", False)
        self.sends_in_request = 0
        self.inside_private_request = True
        try:
            return super().private_request(endpoint, *args, **kwargs)
        finally:
            self.inside_private_request = previous_inside

    def _send_private_request(self, endpoint, data=None, *args, **kwargs):
        if not getattr(self, "inside_private_request", False):
            self.sends_in_request = 0
        self.sends_in_request = getattr(self, "sends_in_request", 0) + 1
        if self.sends_in_request > 1 and data is not None:
            raise ClientError(f"blocked automatic resend of POST {endpoint}")
        return super()._send_private_request(endpoint, data, *args, **kwargs)

    def account_info(self) -> dict:
        return self.private_request("accounts/current_user/?edit=true")["user"]

    def video_rupload(self, path: Path, thumbnail: Optional[Path] = None, to_album: bool = False, **kwargs) -> tuple:
        metadata = read_video_metadata_with_fallback(Path(path))
        upload_id = str(int(time.time() * 1000))
        upload_name = f"{upload_id}_0_{random.randint(1000000000, 9999999999)}"
        rupload_params = {
            "retry_context": json.dumps({"num_step_auto_retry": 0, "num_reupload": 0, "num_step_manual_retry": 0}),
            "media_type": "2",
            "xsharing_user_ids": json.dumps([self.user_id]),
            "upload_id": upload_id,
            "upload_media_duration_ms": str(int(metadata.duration * 1000)),
            "upload_media_width": str(metadata.width),
            "upload_media_height": str(metadata.height),
            "is_threads": "1",
        }
        if to_album:
            rupload_params["is_sidecar"] = "1"
        headers = {
            "Accept-Encoding": "gzip, deflate",
            "X-Instagram-Rupload-Params": json.dumps(rupload_params),
            "X_FB_VIDEO_WATERFALL_ID": str(uuid.uuid4()),
        }
        if to_album:
            headers = {"Segment-Start-Offset": "0", "Segment-Type": "3", **headers}
        upload_url = f"https://{instagrapi_config.API_DOMAIN}/rupload_igvideo/{upload_name}"
        response = self.private.get(upload_url, headers=headers)
        self.request_log(response)
        if response.status_code != 200:
            raise VideoNotUpload(response.text, response=response)
        video_data = Path(path).read_bytes()
        response = self.private.post(
            upload_url,
            data=video_data,
            headers={
                "Offset": "0",
                "X-Entity-Name": upload_name,
                "X-Entity-Length": str(len(video_data)),
                "Content-Type": "application/octet-stream",
                "Content-Length": str(len(video_data)),
                "X-Entity-Type": "video/mp4",
                **headers,
            },
        )
        self.request_log(response)
        if response.status_code != 200:
            raise VideoNotUpload(response.text, response=response)
        return upload_id, metadata.width, metadata.height, metadata.duration, thumbnail

    def login_flow(self) -> bool:
        try:
            self.private_request("feed/text_post_app_timeline/", data=dict(TIMELINE_DATA))
        except ACCOUNT_BLOCK_ERRORS:
            raise
        except (ClientError, *TRANSPORT_NETWORK_ERRORS) as error:
            logger.info("threads_mobile cold start failed: %s", type(error).__name__)
        return True


def android_device(android_version: int, dpi: str, resolution: str, manufacturer: str, model: str, device: str, cpu: str) -> dict:
    return {
        "android_version": android_version,
        "android_release": str(android_version - 20),
        "dpi": dpi,
        "resolution": resolution,
        "manufacturer": manufacturer,
        "model": model,
        "device": device,
        "cpu": cpu,
    }


ANDROID_DEVICES = (
    android_device(34, "450dpi", "1080x2340", "samsung", "SM-A155F", "a15", "mt6789"),
    android_device(34, "450dpi", "1080x2408", "samsung", "SM-A145F", "a14", "mt6769t"),
    android_device(34, "450dpi", "1080x2340", "samsung", "SM-A256E", "a25x", "s5e8835"),
    android_device(34, "450dpi", "1080x2340", "samsung", "SM-A546E", "a54x", "s5e8835"),
    android_device(34, "450dpi", "1080x2400", "samsung", "SM-A057F", "a05s", "qcom"),
    android_device(34, "450dpi", "1080x2340", "samsung", "SM-A346E", "a34x", "mt6877"),
    android_device(34, "450dpi", "1080x2340", "samsung", "SM-S911B", "dm1q", "qcom"),
    android_device(34, "450dpi", "1080x2316", "samsung", "SM-S918B", "dm3q", "qcom"),
    android_device(33, "450dpi", "1080x2400", "samsung", "SM-M236B", "m23xq", "qcom"),
    android_device(33, "440dpi", "1080x2400", "Xiaomi/Redmi", "23021RAA2Y", "tapas", "qcom"),
    android_device(34, "440dpi", "1080x2400", "Xiaomi/Redmi", "23129RAA4G", "sapphire", "qcom"),
    android_device(33, "320dpi", "720x1600", "Xiaomi/Redmi", "23106RN0DA", "gale", "mt6768"),
    android_device(33, "440dpi", "1080x2400", "Xiaomi/Redmi", "2201117TG", "spes", "qcom"),
    android_device(34, "440dpi", "1080x2400", "Xiaomi/POCO", "23049PCD8G", "marble", "qcom"),
    android_device(34, "440dpi", "1220x2712", "Xiaomi/POCO", "23122PCD1G", "duchamp", "mt6897"),
    android_device(33, "320dpi", "720x1612", "OPPO", "CPH2387", "OP4F7FL1", "mt6765"),
)


def device_for_username(username: str) -> dict:
    digest = hashlib.sha256(username.lower().encode()).digest()
    return dict(ANDROID_DEVICES[int.from_bytes(digest[:4], "big") % len(ANDROID_DEVICES)])


def uuids_for_username(username: str) -> dict:
    def seeded(name: str) -> bytes:
        return hashlib.sha256(f"{username.lower()}:v{DEVICE_IDENTITY_VERSION}:{name}".encode()).digest()

    return {
        "phone_id": str(uuid.UUID(bytes=seeded("phone_id")[:16], version=4)),
        "uuid": str(uuid.UUID(bytes=seeded("uuid")[:16], version=4)),
        "advertising_id": str(uuid.UUID(bytes=seeded("advertising_id")[:16], version=4)),
        "android_device_id": f"android-{seeded('android_device_id').hex()[:16]}",
    }


def usdid_settings_for_username(username: str) -> dict:
    def seeded(name: str) -> bytes:
        return hashlib.sha256(f"{username.lower()}:v{DEVICE_IDENTITY_VERSION}:{name}".encode()).digest()

    key = ECC.construct(curve="P-256", d=int.from_bytes(seeded("usdid_key"), "big") % (P256_ORDER - 1) + 1)
    public_key = base64.b64encode(key.public_key().export_key(format="DER"))
    return {
        "usdid": str(uuid.UUID(bytes=seeded("usdid")[:16], version=4)),
        "kid": base64.urlsafe_b64encode(hashlib.sha256(public_key).digest()).decode().rstrip("="),
        "private_key": key.export_key(format="PEM"),
        "registered": False,
    }


def random_device() -> dict:
    return dict(random.choice(ANDROID_DEVICES))


def barcelona_user_agent(device_settings: dict, app: dict = THREADS_APP, locale: str = THREADS_LOCALE) -> str:
    return (
        f"Barcelona {app['app_version']} Android ({device_settings['android_version']}/{device_settings['android_release']}; "
        f"{device_settings['dpi']}; {device_settings['resolution']}; {device_settings['manufacturer']}; "
        f"{device_settings['model']}; {device_settings['device']}; {device_settings['cpu']}; {locale}; {app['version_code']})"
    )


def ignore_step(step: str) -> None:
    return None


class ThreadsMobileClient:
    def __init__(
        self,
        client_factory: Callable[[], Client] = ThreadsInstagrapiClient,
        app: Optional[dict] = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ):
        self.client = client_factory()
        self.app = dict(app or THREADS_APP)
        self.sleep = sleep
        self.lock = asyncio.Lock()
        self.session_loaded = False

    def apply_identity(self, proxy: str, device: Optional[dict] = None) -> None:
        if proxy:
            self.client.set_proxy(proxy)
        self.client.set_locale(THREADS_LOCALE)
        self.client.set_country(THREADS_COUNTRY)
        self.client.set_country_code(THREADS_COUNTRY_CODE)
        self.client.set_timezone_offset(THREADS_TIMEZONE_OFFSET_SECONDS)
        if device:
            self.client.set_device(device)
        self.client.app_id = THREADS_APP_ID
        self.client.set_app(dict(self.app))
        self.client.user_agent = barcelona_user_agent(self.client.device_settings, self.app)

    def refresh_device_identity(self) -> None:
        self.client.set_device(random_device(), reset=True)
        if hasattr(self.client, "usdid_generate"):
            self.client.usdid_generate(force=True)
        self.client.app_id = THREADS_APP_ID
        self.client.set_app(dict(self.app))
        self.client.user_agent = barcelona_user_agent(self.client.device_settings, self.app)

    async def login(
        self,
        username: str,
        password: str,
        two_factor_key: str,
        proxy: str,
        device: Optional[dict] = None,
        retry_device_registration: bool = False,
    ) -> dict:
        fresh_device = device is None and not self.session_loaded
        self.apply_identity(proxy, device or (device_for_username(username) if fresh_device else None))
        if fresh_device:
            self.client.set_uuids(uuids_for_username(username))
            self.client.set_usdid_settings(usdid_settings_for_username(username))
        try:
            code = self.client.totp_generate_code(two_factor_key.replace(" ", "")) if two_factor_key else ""
        except (ValueError, binascii.Error) as error:
            raise ThreadsMobileLoginFailed("two_factor_key is not a valid TOTP secret", reasons.TWO_FACTOR_FAILED) from error
        try:
            async with self.lock:
                await asyncio.to_thread(self.client.login, username, password, verification_code=code)
        except TwoFactorRequired as error:
            if TWO_FACTOR_NO_LOGIN_PAYLOAD in str(error):
                raise ThreadsMobileActionFailed(
                    "Threads accepted the two-factor code but returned no login session", reasons.ACTION_FAILED
                ) from error
            raise ThreadsMobileLoginFailed(
                f"Threads rejected the credentials or the two-factor code: {type(error).__name__}", reasons.TWO_FACTOR_FAILED
            ) from error
        except LOGIN_CREDENTIAL_ERRORS as error:
            raise ThreadsMobileLoginFailed(
                f"Threads rejected the credentials or the two-factor code: {type(error).__name__}", reasons.WRONG_CREDENTIALS
            ) from error
        except ACCOUNT_BLOCK_ERRORS as error:
            raise ThreadsMobileAccountBlocked(f"Threads blocked the login: {type(error).__name__}", block_reason(error)) from error
        except ClientError as error:
            fallback_kind = caa_fallback_kind(error)
            if fallback_kind:
                raise ThreadsMobileAccountBlocked(
                    "Threads did not accept this login: it asks for approval on another device or account recovery "
                    f"(CAA fallback: {fallback_kind}; then {type(error).__name__})",
                    reasons.APPROVAL_REQUIRED,
                ) from error
            if is_usdid_registration_failure(error):
                if retry_device_registration:
                    logger.info("threads_mobile usdid rejected, retrying once with a new device and usdid key")
                    self.session_loaded = False
                    self.refresh_device_identity()
                    return await self.login(username, password, two_factor_key, proxy, device=self.client.device_settings)
                raise ThreadsMobileActionFailed(
                    "Threads rejected the device registration (USDID) before checking the credentials",
                    reasons.DEVICE_REGISTRATION_FAILED,
                ) from error
            raise ThreadsMobileActionFailed(f"Threads login failed: {type(error).__name__}", client_error_reason(error)) from error
        except TRANSPORT_NETWORK_ERRORS as error:
            raise ThreadsMobileActionFailed(f"Threads login did not reach Threads: {type(error).__name__}", reasons.NETWORK) from error
        if not self.client.authorization:
            raise ThreadsMobileLoginFailed("Threads login returned no bearer token")
        logger.info("threads_mobile login done")
        return self.client.get_settings()

    def load_session(self, settings: dict, proxy: str) -> None:
        self.client.set_settings(settings)
        self.session_loaded = True
        if proxy:
            self.client.set_proxy(proxy)
        self.client.app_id = THREADS_APP_ID
        self.client.set_app(dict(self.app))
        self.client.user_agent = barcelona_user_agent(self.client.device_settings, self.app)

    def dump_session(self) -> dict:
        return self.client.get_settings()

    async def post_state(self, post_url: str) -> dict:
        media_id = self._media_id(post_url)
        result = await self._request(f"text_feed/{media_id}/replies/")
        return target_post(result, media_id)

    async def view_post(self, post_url: str, on_step: Optional[Callable[[str], None]] = None) -> dict:
        on_step = on_step or ignore_step
        media_id = self._media_id(post_url)
        on_step("view_post")
        result = await self._request(f"text_feed/{media_id}/replies/")
        return {"post": parse_post(target_post(result, media_id)), "replies": posts_from_threads(result.get("reply_threads"))}

    async def view_profile(self, username: str, on_step: Optional[Callable[[str], None]] = None) -> dict:
        on_step = on_step or ignore_step
        on_step("view_profile")
        user_id = await self._user_id(username)
        friendship = await self._request(f"friendships/show/{user_id}/")
        profile = await self._request(f"text_feed/{user_id}/profile/")
        return {
            "user_id": user_id,
            "username": username,
            "following": bool(friendship.get("following")),
            "requested": bool(friendship.get("outgoing_request")),
            "posts": posts_from_threads(profile.get("threads")),
        }

    async def get_notifications(self, on_step: Optional[Callable[[str], None]] = None) -> dict:
        on_step = on_step or ignore_step
        on_step("view_notifications")
        result = await self._request("text_feed/text_app_notifications/", params=dict(NOTIFICATIONS_PARAMS))
        stories = [story for key in ("priority_stories", "new_stories", "old_stories") for story in result.get(key) or []]
        return {"count": len(stories), "next_max_id": result.get("next_max_id")}

    async def like(self, post_url: str, on_step: Optional[Callable[[str], None]] = None) -> ThreadsMobileResult:
        on_step = on_step or ignore_step
        on_step("view_post")
        post = await self.post_state(post_url)
        if post.get("has_liked") is True:
            return ThreadsMobileResult(output=True, detail={"already_liked": True})
        await self._pause(VIEW_PAUSE_SECONDS)
        on_step("send_like")
        media_id = self._media_id(post_url)
        owner_id = str((post.get("user") or {}).get("pk") or "")
        target = f"{media_id}_{owner_id}" if owner_id else media_id
        await self._request(f"media/{target}/like/", {**self._base_data(), "media_id": target, "container_module": "ig_text_feed_timeline", "radio_type": "wifi-none"})
        on_step("verify_like")
        after = await self.post_state(post_url)
        if after.get("has_liked") is not True:
            raise ThreadsMobileActionFailed("post is not liked after the like request")
        return ThreadsMobileResult(output=True, detail={"like_count": after.get("like_count")})

    async def reply(self, post_url: str, text: str, on_step: Optional[Callable[[str], None]] = None) -> ThreadsMobileResult:
        return await self._publish_text_post("reply", post_url, text, {"reply_control": 0, "reply_id": self._media_id(post_url)}, on_step)

    async def quote(self, post_url: str, text: str, on_step: Optional[Callable[[str], None]] = None) -> ThreadsMobileResult:
        return await self._publish_text_post("quote", post_url, text, {"reply_control": 0, "quoted_post_id": self._media_id(post_url)}, on_step)

    async def post(
        self, text: str, on_step: Optional[Callable[[str], None]] = None, media_paths: Sequence[str] = ()
    ) -> ThreadsMobileResult:
        on_step = on_step or ignore_step
        media = post_media(media_paths)
        on_step("compose_post")
        await self._pause(REPLY_THINK_PAUSE_SECONDS)
        with tempfile.TemporaryDirectory() as cover_directory:
            uploads = [await self._upload_media(item, len(media) > 1, cover_directory, on_step) for item in media]
        return await self._send_text_post("post", text, {"reply_control": 0}, on_step, uploads)

    async def _upload_media(self, media: Path, to_album: bool, cover_directory: str, on_step: Callable[[str], None]) -> dict:
        on_step("upload_media")
        if not is_video(media):
            upload_id, _, _ = await self._call(self.client.photo_rupload, media, to_album=to_album)
            return {"upload_id": str(upload_id)}
        cover = await asyncio.to_thread(video_cover, media, cover_directory)
        upload_id, width, height, duration, _ = await self._call(self.client.video_rupload, media, cover, to_album=to_album)
        await self._call(self.client.photo_rupload, cover, str(upload_id), to_album=to_album)
        video = {
            "length": duration,
            "clips": [{"length": duration, "source_type": "4"}],
            "poster_frame_index": 0,
            "audio_muted": False,
        }
        await self._request_while_transcoding(
            "media/upload_finish/?video=1",
            {
                **self._base_data(),
                "timezone_offset": str(self.client.timezone_offset),
                "source_type": "4",
                "device_id": self.client.android_device_id,
                "upload_id": str(upload_id),
                **video,
            },
            TRANSCODE_MAXIMUM_ATTEMPTS,
        )
        return {"upload_id": str(upload_id), **video, "extra": {"source_width": width, "source_height": height}}

    async def _publish_text_post(
        self, action: str, post_url: str, text: str, text_post_app_info: dict, on_step: Optional[Callable[[str], None]]
    ) -> ThreadsMobileResult:
        on_step = on_step or ignore_step
        on_step("view_post")
        await self.post_state(post_url)
        await self._pause(REPLY_THINK_PAUSE_SECONDS)
        return await self._send_text_post(action, text, text_post_app_info, on_step)

    async def _send_text_post(
        self, action: str, text: str, text_post_app_info: dict, on_step: Callable[[str], None], uploads: Sequence[dict] = ()
    ) -> ThreadsMobileResult:
        on_step(f"type_{action}")
        await self.sleep(min(len(text) * random.uniform(*TYPING_SECONDS_PER_CHARACTER), TYPING_PAUSE_LIMIT_SECONDS))
        on_step(f"send_{action}")
        data = {
            **self._base_data(),
            "text_post_app_info": json.dumps(text_post_app_info),
            "timezone_offset": str(self.client.timezone_offset),
            "source_type": "4",
            "device_id": self.client.android_device_id,
            "caption": text,
            "upload_id": str(int(time.time() * 1000)),
            "device": json.dumps({key: self.client.device_settings.get(key) for key in ("manufacturer", "model", "android_version", "android_release")}),
            "publish_mode": "text_post",
        }
        endpoint = "media/configure_text_only_post/"
        if len(uploads) == 1:
            endpoint = "media/configure_text_post_app_feed/?video=1" if "length" in uploads[0] else "media/configure_text_post_app_feed/"
            data.pop("publish_mode")
            data.update({**uploads[0], "scene_capture_type": ""})
        elif uploads:
            endpoint = "media/configure_text_post_app_sidecar/"
            data.pop("publish_mode")
            data.update({
                "client_sidecar_id": str(int(time.time() * 1000)),
                "children_metadata": [
                    {**upload, "source_type": "4", "timezone_offset": str(self.client.timezone_offset), "scene_capture_type": ""}
                    for upload in uploads
                ],
            })
        attempts = TRANSCODE_MAXIMUM_ATTEMPTS if any("length" in upload for upload in uploads) else 1
        result = await self._request_while_transcoding(endpoint, data, attempts)
        on_step(f"verify_{action}")
        media = result.get("media") or {}
        code = media.get("code")
        if result.get("status") != "ok" or not code:
            raise ThreadsMobileActionFailed(f"{action} response has no post code")
        username = (media.get("user") or {}).get("username") or self.client.username
        return ThreadsMobileResult(output=f"{THREADS_WEB_BASE_URL}/@{username}/post/{code}", detail={"code": code})

    async def repost(self, post_url: str, on_step: Optional[Callable[[str], None]] = None) -> ThreadsMobileResult:
        on_step = on_step or ignore_step
        on_step("view_post")
        post = await self.post_state(post_url)
        share_info = (post.get("text_post_app_info") or {}).get("share_info") or {}
        if share_info.get("is_reposted_by_viewer") is True:
            return ThreadsMobileResult(output=True, detail={"already_reposted": True})
        if share_info.get("can_repost") is False:
            raise ThreadsMobileActionFailed("Threads does not allow reposting this post")
        await self._pause(VIEW_PAUSE_SECONDS)
        on_step("send_repost")
        result = await self._request("repost/create_repost/", {**self._base_data(), "media_id": self._media_id(post_url)})
        if result.get("status") != "ok" or not result.get("repost_id"):
            raise ThreadsMobileActionFailed("repost response has no repost id")
        return ThreadsMobileResult(output=True, detail={"repost_id": str(result.get("repost_id"))})

    async def follow(self, username: str, on_step: Optional[Callable[[str], None]] = None) -> ThreadsMobileResult:
        on_step = on_step or ignore_step
        on_step("view_profile")
        user_id = await self._user_id(username)
        friendship = await self._request(f"friendships/show/{user_id}/")
        if friendship.get("following") or friendship.get("outgoing_request"):
            return ThreadsMobileResult(
                output=True,
                detail={"already_following": True, "following": bool(friendship.get("following")), "requested": bool(friendship.get("outgoing_request"))},
            )
        await self._pause(VIEW_PAUSE_SECONDS)
        on_step("send_follow")
        result = await self._request(f"friendships/create/{user_id}/", {**self._base_data(), "user_id": user_id, "radio_type": "wifi-none"})
        status = result.get("friendship_status") or {}
        if not (status.get("following") or status.get("outgoing_request")):
            raise ThreadsMobileActionFailed("friendship status is not following after the follow request")
        return ThreadsMobileResult(output=True, detail={"following": bool(status.get("following")), "requested": bool(status.get("outgoing_request"))})

    async def get_timeline(self, max_id: Optional[str] = None, on_step: Optional[Callable[[str], None]] = None) -> dict:
        on_step = on_step or ignore_step
        on_step("view_feed")
        data = dict(TIMELINE_DATA)
        if max_id:
            data["max_id"] = max_id
            data["reason"] = "pagination"
        result = await self._request("feed/text_post_app_timeline/", data)
        return {"posts": posts_from_threads(result.get("feed_items")), "next_max_id": result.get("next_max_id")}

    async def _user_id(self, username: str) -> str:
        profile = await self._request(f"users/{username}/usernameinfo/")
        user_id = str((profile.get("user") or {}).get("pk") or "")
        if not user_id:
            raise ThreadsMobileActionFailed("profile has no user id")
        return user_id

    @staticmethod
    def _media_id(post_url: str) -> str:
        try:
            return media_id_from_post_url(post_url)
        except ThreadsWebActionFailed as error:
            raise ThreadsMobileActionFailed(str(error)) from error

    def _base_data(self) -> dict:
        return {"_uid": str(self.client.user_id), "_uuid": self.client.uuid}

    async def _request_while_transcoding(self, endpoint: str, data: dict, attempts: int) -> dict:
        for attempt in range(1, attempts + 1):
            try:
                result = await self._request(endpoint, data)
            except ThreadsMobileActionFailed as error:
                if attempt == attempts or not transcode_pending(error):
                    raise
            else:
                if attempt == attempts or TRANSCODE_PENDING_MARKER not in str(result.get("message", "")).lower():
                    return result
            await self._pause(TRANSCODE_WAIT_SECONDS)

    async def _request(self, endpoint: str, data: Optional[dict] = None, params: Optional[dict] = None) -> dict:
        if params is not None:
            return await self._call(self.client.private_request, endpoint, params=params)
        if data is None:
            return await self._call(self.client.private_request, endpoint)
        return await self._call(self.client.private_request, endpoint, data)

    async def _call(self, function: Callable, *args, **kwargs):
        try:
            async with self.lock:
                return await asyncio.to_thread(function, *args, **kwargs)
        except SESSION_ERRORS as error:
            raise ThreadsMobileSessionRejected("Threads rejected the saved session") from error
        except ACCOUNT_BLOCK_ERRORS as error:
            raise ThreadsMobileAccountBlocked(f"Threads blocked the account: {type(error).__name__}", block_reason(error)) from error
        except THROTTLE_ERRORS as error:
            raise ThreadsMobileActionFailed(f"Threads rate limited the request: {type(error).__name__}", reasons.RATE_LIMITED) from error
        except ClientError as error:
            if any(marker in str(error).lower() for marker in ACTION_REFUSED_MARKERS):
                raise ThreadsMobileAccountBlocked(f"Threads refused the action for this account: {error}", reasons.ACTION_REFUSED) from error
            raise ThreadsMobileActionFailed(f"Threads request failed: {type(error).__name__}", client_error_reason(error)) from error
        except TRANSPORT_NETWORK_ERRORS as error:
            raise ThreadsMobileActionFailed(f"Threads request did not reach Threads: {type(error).__name__}", reasons.NETWORK) from error

    async def _pause(self, bounds: tuple) -> None:
        await self.sleep(random.uniform(*bounds))
