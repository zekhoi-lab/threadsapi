import binascii
import json
import socket
import time

import pytest
import requests
from curl_cffi.requests import exceptions as curl_exceptions
from instagrapi import Client
from instagrapi.exceptions import (
    AccountSuspended,
    BadPassword,
    ChallengeRequired,
    ClientConnectionError,
    ClientError,
    ClientGraphqlError,
    ClientNeedsUpgradeError,
    FeedbackRequired,
    LoginRequired,
    PhotoNotUpload,
    PleaseWaitFewMinutes,
    TwoFactorRequired,
    UnknownError,
    UserNotFound,
)

from threads_api.mobile import client as mobile_client_module
from threads_api.mobile import (
    ANDROID_DEVICES,
    THREADS_APP_ID,
    ThreadsInstagrapiClient,
    ThreadsMobileAccountBlocked,
    ThreadsMobileActionFailed,
    ThreadsMobileClient,
    ThreadsMobileLoginFailed,
    ThreadsMobileSessionRejected,
    device_for_username,
)
from threads_api.mobile.client import (
    NETWORK_ERRORS,
    REQUEST_TIMEOUT_SECONDS,
    TRANSPORT_NETWORK_ERRORS,
    usdid_settings_for_username,
    uuids_for_username,
)

POST_URL = "https://www.threads.com/@author/post/B1LbfVPlwIA"
MEDIA_ID = "2110901750722920960"
DEVICE = {
    "android_version": 34,
    "android_release": "14",
    "dpi": "480dpi",
    "resolution": "1080x2400",
    "manufacturer": "samsung",
    "device": "r8quex",
    "model": "SM-G781U1",
    "cpu": "qcom",
}


def thread_with(post, ancestors=()):
    items = [{"post": ancestor} for ancestor in ancestors] + [{"post": {"pk": int(MEDIA_ID), **post}}]
    return {"status": "ok", "containing_thread": {"thread_items": items}}


class FakeInstagrapi:
    def __init__(self, responses=None, login_error=None):
        self.responses = list(responses or [])
        self.login_error = login_error
        self.requests = []
        self.request_params = []
        self.uploads = []
        self.upload_responses = []
        self.device_settings = dict(DEVICE)
        self.user_agent = "Instagram 449.0.0.52.84 Android"
        self.app_id = "567067343352427"
        self.authorization = ""
        self.user_id = 47364922166
        self.uuid = "uuid-1"
        self.android_device_id = "android-1"
        self.timezone_offset = 25200
        self.username = "threads_user"
        self.proxy = None
        self.login_code = None
        self.settings = {}

    def set_proxy(self, proxy):
        self.proxy = proxy

    def set_locale(self, locale):
        self.locale = locale

    def set_country(self, country):
        self.country = country

    def set_country_code(self, country_code):
        self.country_code = country_code

    def set_timezone_offset(self, seconds):
        self.timezone_offset = seconds

    def set_usdid_settings(self, settings=None):
        self.usdid_settings = settings or {}

    def set_uuids(self, uuids):
        self.phone_id = uuids["phone_id"]
        self.uuid = uuids["uuid"]
        self.advertising_id = uuids["advertising_id"]
        self.android_device_id = uuids["android_device_id"]

    def set_device(self, device):
        self.device_settings.update(device)

    def set_app(self, app):
        self.device_settings.update(app)

    def totp_generate_code(self, key):
        if key == "NOT-BASE32":
            raise binascii.Error("bad secret")
        return "123456"

    def login(self, username, password, verification_code=""):
        if self.login_error:
            raise self.login_error
        self.login_code = verification_code
        self.authorization = "Bearer IGT:2:token"
        return True

    def get_settings(self):
        return {"authorization_data": {"sessionid": "s"}, "device_settings": dict(self.device_settings)}

    def set_settings(self, settings):
        self.settings = settings
        self.device_settings.update(settings.get("device_settings", {}))
        self.user_agent = "Instagram 458.0.0.0.109 Android"

    def photo_rupload(self, path, upload_id="", to_album=False):
        if upload_id:
            self.uploads.append(("cover", upload_id, to_album))
            return upload_id, 544, 428
        self.uploads.append((path.name, to_album))
        response = self.upload_responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response, 1080, 1350

    def video_rupload(self, path, thumbnail=None, to_album=False):
        self.uploads.append((path.name, to_album))
        return self.upload_responses.pop(0), 544, 428, 3.52, thumbnail

    def private_request(self, endpoint, data=None, params=None):
        self.requests.append((endpoint, data))
        self.request_params.append(params)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


async def no_sleep(seconds):
    return None


def make_client(fake):
    return ThreadsMobileClient(client_factory=lambda: fake, sleep=no_sleep)


@pytest.mark.asyncio
async def test_login_uses_the_threads_app_identity_and_returns_the_settings():
    fake = FakeInstagrapi()
    client = make_client(fake)

    settings = await client.login("threads_user", "secret", "JBSWY3DPEHPK3PXP", "http://proxy.example:5000")

    assert settings["authorization_data"] == {"sessionid": "s"}
    assert fake.app_id == THREADS_APP_ID
    device = device_for_username("threads_user")
    assert fake.user_agent.startswith(f"Barcelona 458.0.0.0.109 Android ({device['android_version']}/{device['android_release']};")
    assert f"; {device['model']}; {device['device']};" in fake.user_agent
    assert fake.user_agent.endswith("id_ID; 512807025)")
    assert fake.device_settings["bloks_versioning_id"].startswith("65a59e2c")
    assert (fake.proxy, fake.login_code) == ("http://proxy.example:5000", "123456")



def device_ids(fake):
    return (fake.phone_id, fake.uuid, fake.advertising_id, fake.android_device_id)


@pytest.mark.asyncio
async def test_fresh_logins_of_one_username_show_the_same_device_ids():
    first, second, other = FakeInstagrapi(), FakeInstagrapi(), FakeInstagrapi()

    await make_client(first).login("threads_user", "secret", "", "")
    await make_client(second).login("Threads_User", "secret", "", "")
    await make_client(other).login("other_user", "secret", "", "")

    assert device_ids(first) == device_ids(second)
    assert first.android_device_id.startswith("android-") and len(first.android_device_id) == 24
    assert all(first_id != other_id for first_id, other_id in zip(device_ids(first), device_ids(other)))


@pytest.mark.asyncio
async def test_login_with_a_saved_session_keeps_the_saved_device_ids():
    fake = FakeInstagrapi()
    client = make_client(fake)
    client.load_session({"uuids": {}}, "")
    fake.android_device_id = "android-saved"

    await client.login("threads_user", "secret", "", "")

    assert fake.android_device_id == "android-saved"

@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("login_error", "expected_error", "expected_reason"),
    [
        (BadPassword("bad password"), ThreadsMobileLoginFailed, "wrong_credentials"),
        (TwoFactorRequired("two factor"), ThreadsMobileLoginFailed, "two_factor_failed"),
        (ChallengeRequired("challenge"), ThreadsMobileAccountBlocked, "checkpoint"),
        (AccountSuspended("suspended"), ThreadsMobileAccountBlocked, "suspended"),
        (FeedbackRequired("feedback"), ThreadsMobileAccountBlocked, "feedback_required"),
        (UserNotFound("no user"), ThreadsMobileLoginFailed, "wrong_credentials"),
        (ClientConnectionError("proxy reset"), ThreadsMobileActionFailed, "network"),
        (ClientNeedsUpgradeError("upgrade"), ThreadsMobileActionFailed, "action_failed"),
        (
            TwoFactorRequired("Instagram accepted the Bloks two-factor verification request, but the response did not include an embedded login payload."),
            ThreadsMobileActionFailed,
            "action_failed",
        ),
        (
            ClientGraphqlError("[{'summary': 'Pendaftaran USDID Gagal', 'code': 4789001, 'path': ['usdid_registration']}]"),
            ThreadsMobileActionFailed,
            "device_registration_failed",
        ),
        (ClientGraphqlError("[{'path': ['xdt_text_feed']}]"), ThreadsMobileActionFailed, "action_failed"),
    ],
)
async def test_login_maps_instagrapi_errors(login_error, expected_error, expected_reason):
    client = make_client(FakeInstagrapi(login_error=login_error))

    with pytest.raises(expected_error) as error_info:
        await client.login("threads_user", "secret", "", "")

    assert error_info.value.reason == expected_reason


def test_device_for_username_is_stable_per_account_and_varies_across_accounts():
    usernames = [f"research_account_{number}" for number in range(40)]

    assert device_for_username("Threads_User") == device_for_username("threads_user")
    assert all(device_for_username(name) in ANDROID_DEVICES for name in usernames)
    assert len({device_for_username(name)["model"] for name in usernames}) >= 8


@pytest.mark.asyncio
async def test_login_keeps_the_device_of_a_saved_session():
    saved_device = {**DEVICE, "model": "Saved Phone", "device": "saved"}
    fake = FakeInstagrapi()
    client = make_client(fake)
    client.load_session({"device_settings": saved_device}, "")

    await client.login("threads_user", "secret", "", "")

    assert fake.device_settings["model"] == "Saved Phone"
    assert "; Saved Phone; saved;" in fake.user_agent


@pytest.mark.asyncio
async def test_login_reports_a_caa_fallback_as_an_account_block():
    error = ClientNeedsUpgradeError("old version")
    error.caa_initial_outcome = {"result": {"layout": "CAA_LOGIN_FALLBACK:fallback_triggered CAA_LOGIN_FORM:account_list"}}
    client = make_client(FakeInstagrapi(login_error=error))

    with pytest.raises(ThreadsMobileAccountBlocked) as error_info:
        await client.login("threads_user", "secret", "", "")

    assert error_info.value.reason == "approval_required"
    assert "CAA fallback: fallback_triggered; then ClientNeedsUpgradeError" in str(error_info.value)


def test_load_session_keeps_the_barcelona_user_agent():
    fake = FakeInstagrapi()
    client = make_client(fake)

    client.load_session({"device_settings": DEVICE}, "http://proxy.example:5000")

    assert fake.user_agent.startswith("Barcelona 458.0.0.0.109")
    assert fake.app_id == THREADS_APP_ID and fake.proxy == "http://proxy.example:5000"


def test_login_flow_runs_a_threads_cold_start_instead_of_the_reels_tray(monkeypatch):
    client = ThreadsInstagrapiClient()
    endpoints = []
    monkeypatch.setattr(client, "private_request", lambda endpoint, data=None: endpoints.append(endpoint) or {})

    assert client.login_flow() is True
    assert endpoints == ["feed/text_post_app_timeline/"]


def failing_cold_start(error: Exception):
    def private_request(endpoint, data=None):
        raise error

    return private_request


@pytest.mark.parametrize(
    "error", [AccountSuspended("suspended"), ChallengeRequired("challenge"), FeedbackRequired("feedback")]
)
def test_login_flow_reports_an_account_block_from_the_cold_start(monkeypatch, error):
    client = ThreadsInstagrapiClient()
    monkeypatch.setattr(client, "private_request", failing_cold_start(error))

    with pytest.raises(type(error)):
        client.login_flow()


@pytest.mark.parametrize("error", [ClientError("server error"), requests.exceptions.ConnectionError("reset")])
def test_login_flow_ignores_any_other_cold_start_failure(monkeypatch, error):
    client = ThreadsInstagrapiClient()
    monkeypatch.setattr(client, "private_request", failing_cold_start(error))

    assert client.login_flow() is True


@pytest.mark.asyncio
async def test_like_sends_the_owner_scoped_media_id_and_checks_has_liked():
    fake = FakeInstagrapi([
        thread_with({"has_liked": False, "like_count": 72, "user": {"pk": 65153546706}}),
        {"status": "ok"},
        thread_with({"has_liked": True, "like_count": 73}),
    ])

    result = await make_client(fake).like(POST_URL)

    endpoint, data = fake.requests[1]
    assert result.output is True and result.detail == {"like_count": 73}
    assert endpoint == f"media/{MEDIA_ID}_65153546706/like/"
    assert data["_uid"] == "47364922166" and data["media_id"] == f"{MEDIA_ID}_65153546706"


@pytest.mark.asyncio
async def test_like_does_not_send_a_request_for_an_already_liked_post():
    fake = FakeInstagrapi([thread_with({"has_liked": True})])

    result = await make_client(fake).like(POST_URL)

    assert result.detail == {"already_liked": True}
    assert len(fake.requests) == 1


@pytest.mark.asyncio
async def test_like_fails_when_the_read_back_is_not_liked():
    fake = FakeInstagrapi([thread_with({"has_liked": False}), {"status": "ok"}, thread_with({"has_liked": False})])

    with pytest.raises(ThreadsMobileActionFailed):
        await make_client(fake).like(POST_URL)


@pytest.mark.asyncio
async def test_like_refused_by_threads_is_an_account_block_without_retry():
    fake = FakeInstagrapi([thread_with({"has_liked": False}), UnknownError("Sorry, you cannot like this media")])

    with pytest.raises(ThreadsMobileAccountBlocked) as error_info:
        await make_client(fake).like(POST_URL)

    assert error_info.value.reason == "action_refused"
    assert len(fake.requests) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("action, target_key, other_key", [("reply", "reply_id", "quoted_post_id"), ("quote", "quoted_post_id", "reply_id")])
async def test_reply_and_quote_send_a_text_post_linked_to_the_target_and_return_its_url(action, target_key, other_key):
    fake = FakeInstagrapi([thread_with({}), {"status": "ok", "media": {"code": "DgSBDnqkgbV", "user": {"username": "threads_user"}}}])

    result = await getattr(make_client(fake), action)(POST_URL, "Mantap!")

    endpoint, data = fake.requests[1]
    app_info = json.loads(data["text_post_app_info"])
    assert result.output == "https://www.threads.com/@threads_user/post/DgSBDnqkgbV"
    assert endpoint == "media/configure_text_only_post/"
    assert app_info[target_key] == MEDIA_ID
    assert other_key not in app_info
    assert (data["caption"], data["publish_mode"]) == ("Mantap!", "text_post")


@pytest.mark.asyncio
async def test_quote_fails_without_a_post_code():
    fake = FakeInstagrapi([thread_with({}), {"status": "fail"}])

    with pytest.raises(ThreadsMobileActionFailed, match="quote response has no post code"):
        await make_client(fake).quote(POST_URL, "Mantap!")


@pytest.mark.asyncio
async def test_post_publishes_an_original_text_post_without_a_target():
    fake = FakeInstagrapi([{"status": "ok", "media": {"code": "DgSBDnqkgbV", "user": {"username": "threads_user"}}}])

    result = await make_client(fake).post("Selamat pagi!")

    endpoint, data = fake.requests[0]
    app_info = json.loads(data["text_post_app_info"])
    assert result.output == "https://www.threads.com/@threads_user/post/DgSBDnqkgbV"
    assert result.detail == {"code": "DgSBDnqkgbV"}
    assert endpoint == "media/configure_text_only_post/"
    assert "reply_id" not in app_info and "quoted_post_id" not in app_info
    assert (data["caption"], data["publish_mode"]) == ("Selamat pagi!", "text_post")
    assert len(fake.requests) == 1


@pytest.mark.asyncio
async def test_post_fails_without_a_post_code():
    fake = FakeInstagrapi([{"status": "fail"}])

    with pytest.raises(ThreadsMobileActionFailed, match="post response has no post code"):
        await make_client(fake).post("Selamat pagi!")


@pytest.mark.asyncio
async def test_get_timeline_parses_feed_posts_and_paginates():
    page = {
        "feed_items": [
            {"thread_items": [{"post": {"pk": 111, "code": "AAA", "user": {"pk": 1, "username": "alice"}}}]},
            {
                "thread_items": [
                    {"post": {"pk": 222, "code": "BBB", "user": {"pk": 2, "username": "bob"}}},
                    {"post": {"user": {"username": "no_code"}}},
                ]
            },
        ],
        "next_max_id": "cursor-2",
    }
    fake = FakeInstagrapi([page, {"feed_items": [], "next_max_id": None}])
    client = make_client(fake)

    first = await client.get_timeline()
    second = await client.get_timeline("cursor-2")

    assert first["next_max_id"] == "cursor-2"
    assert [post["code"] for post in first["posts"]] == ["AAA", "BBB"]
    assert first["posts"][0] == {
        "post_url": "https://www.threads.com/@alice/post/AAA",
        "code": "AAA",
        "media_id": "111",
        "username": "alice",
        "user_id": "1",
        "has_liked": None,
        "following": None,
    }
    assert fake.requests[0] == ("feed/text_post_app_timeline/", {"pagination_source": "text_post_feed_threads", "reason": "cold_start_fetch"})
    assert fake.requests[1][1]["max_id"] == "cursor-2"
    assert fake.requests[1][1]["reason"] == "pagination"
    assert second["posts"] == []


@pytest.mark.asyncio
async def test_repost_and_follow_check_the_response():
    fake = FakeInstagrapi([
        thread_with({}),
        {"status": "ok", "repost_id": 1},
        {"status": "ok", "user": {"pk": 80416846241}},
        {"status": "ok", "following": False, "outgoing_request": False},
        {"status": "ok", "friendship_status": {"following": True}},
    ])
    client = make_client(fake)

    repost = await client.repost(POST_URL)
    follow = await client.follow("onlyfaadz")

    assert repost.detail == {"repost_id": "1"} and fake.requests[1][0] == "repost/create_repost/"
    assert follow.detail == {"following": True, "requested": False}
    assert fake.requests[3][0] == "friendships/show/80416846241/"
    assert fake.requests[4][0] == "friendships/create/80416846241/"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error", "expected_error"),
    [
        (LoginRequired("login_required"), ThreadsMobileSessionRejected),
        (FeedbackRequired("feedback_required"), ThreadsMobileAccountBlocked),
        (PleaseWaitFewMinutes("wait"), ThreadsMobileActionFailed),
    ],
)
async def test_requests_map_instagrapi_errors(error, expected_error):
    with pytest.raises(expected_error):
        await make_client(FakeInstagrapi([error])).post_state(POST_URL)


@pytest.mark.asyncio
async def test_login_rejects_an_invalid_totp_secret_before_logging_in():
    fake = FakeInstagrapi()

    with pytest.raises(ThreadsMobileLoginFailed):
        await make_client(fake).login("threads_user", "secret", "NOT-BASE32", "")

    assert fake.login_code is None


@pytest.mark.asyncio
async def test_post_state_uses_the_target_post_not_an_ancestor():
    fake = FakeInstagrapi([thread_with({"has_liked": False}, ancestors=[{"pk": 1, "has_liked": True}])])

    post = await make_client(fake).post_state(POST_URL)

    assert post["has_liked"] is False


@pytest.mark.asyncio
async def test_post_state_fails_when_the_target_post_is_missing():
    fake = FakeInstagrapi([{"status": "ok", "containing_thread": {"thread_items": [{"post": {"pk": 1}}]}}])

    with pytest.raises(ThreadsMobileActionFailed):
        await make_client(fake).post_state(POST_URL)


@pytest.mark.asyncio
async def test_actions_reject_non_post_urls_before_any_request():
    fake = FakeInstagrapi()

    with pytest.raises(ThreadsMobileActionFailed):
        await make_client(fake).like("https://www.threads.com/@author")

    assert fake.requests == []



@pytest.mark.asyncio
@pytest.mark.parametrize(
    "share_info, expected_error",
    [({"is_reposted_by_viewer": True, "can_repost": True}, None), ({"is_reposted_by_viewer": False, "can_repost": False}, ThreadsMobileActionFailed)],
)
async def test_repost_never_sends_for_an_already_reposted_or_locked_post(share_info, expected_error):
    fake = FakeInstagrapi([thread_with({"text_post_app_info": {"share_info": share_info}})])
    client = make_client(fake)

    if expected_error:
        with pytest.raises(expected_error):
            await client.repost(POST_URL)
    else:
        result = await client.repost(POST_URL)
        assert result.detail == {"already_reposted": True}

    assert [request[0] for request in fake.requests] == [f"text_feed/{MEDIA_ID}/replies/"]

def test_instagrapi_client_blocks_automatic_post_resends(monkeypatch):
    sent = []

    def fake_send(self, endpoint, data=None, *args, **kwargs):
        sent.append((endpoint, data))
        return {}

    def resending_private_request(self, endpoint, data=None, **kwargs):
        self._send_private_request(endpoint, data=data)
        return self._send_private_request(endpoint, data=data)

    monkeypatch.setattr(Client, "_send_private_request", fake_send)
    monkeypatch.setattr(Client, "private_request", resending_private_request)
    client = ThreadsInstagrapiClient()

    client.private_request("text_feed/1/replies/")
    with pytest.raises(ClientError):
        client.private_request("media/configure_text_only_post/", data={"caption": "x"})

    assert sent == [("text_feed/1/replies/", None), ("text_feed/1/replies/", None), ("media/configure_text_only_post/", {"caption": "x"})]
    assert client.with_challenge_flow is False and client.session_retry_total == 0


def test_instagrapi_client_allows_a_direct_send_after_a_finished_request(monkeypatch):
    sent = []

    def fake_send(self, endpoint, data=None, *args, **kwargs):
        sent.append(endpoint)
        return {}

    monkeypatch.setattr(Client, "_send_private_request", fake_send)
    monkeypatch.setattr(Client, "private_request", lambda self, endpoint, data=None, **kwargs: self._send_private_request(endpoint, data=data))
    client = ThreadsInstagrapiClient()

    client.private_request("bloks/apps/com.bloks.www.caa.login.process_client_data_and_redirect/", data={"step": "1"})
    client._send_private_request("launcher/sync/", {"id": "uuid", "server_config_retrieval": "1"})

    assert sent == ["bloks/apps/com.bloks.www.caa.login.process_client_data_and_redirect/", "launcher/sync/"]



def test_instagrapi_client_times_out_private_api_requests_but_not_direct_uploads(monkeypatch):
    timeouts = []

    def fake_request(self, method, url, **kwargs):
        timeouts.append((url, kwargs.get("timeout")))
        return FakeUploadResponse(200)

    monkeypatch.setattr(requests.Session, "request", fake_request)
    monkeypatch.setattr(Client, "private_request", lambda self, endpoint, data=None, **kwargs: self.private.post(endpoint, data=data))
    client = ThreadsInstagrapiClient()

    client.private_request("feed/text_post_app_timeline/", data={})
    client.private.post("rupload_igphoto/1")

    assert timeouts == [("feed/text_post_app_timeline/", REQUEST_TIMEOUT_SECONDS), ("rupload_igphoto/1", None)]


def test_instagrapi_client_stops_a_stalled_private_request(monkeypatch):
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    monkeypatch.setattr(mobile_client_module, "REQUEST_TIMEOUT_SECONDS", 0.5)
    monkeypatch.setattr(Client, "private_request", lambda self, endpoint, **kwargs: self.private.get(endpoint))
    client = ThreadsInstagrapiClient()
    started = time.monotonic()

    try:
        with pytest.raises(NETWORK_ERRORS + TRANSPORT_NETWORK_ERRORS):
            client.private_request(f"http://127.0.0.1:{listener.getsockname()[1]}/stall")
    finally:
        listener.close()

    assert time.monotonic() - started < 5


class FakeUploadResponse:
    def __init__(self, status_code):
        self.status_code = status_code
        self.text = "{}"


class FakeUploadSession:
    def __init__(self, status_codes):
        self.status_codes = list(status_codes)
        self.sent = []

    def get(self, url, headers=None):
        self.sent.append(("GET", url, headers, None))
        return FakeUploadResponse(self.status_codes.pop(0))

    def post(self, url, data=None, headers=None):
        self.sent.append(("POST", url, headers, data))
        return FakeUploadResponse(self.status_codes.pop(0))


@pytest.mark.parametrize("to_album", [False, True])
def test_instagrapi_client_uploads_videos_as_threads_media(monkeypatch, tmp_path, to_album):
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"video-bytes")
    monkeypatch.setattr(mobile_client_module, "read_video_metadata_with_fallback", lambda path: type("Metadata", (), {"width": 544, "height": 428, "duration": 3.52})())
    monkeypatch.setattr(ThreadsInstagrapiClient, "user_id", 47364922166)
    client = ThreadsInstagrapiClient()
    client.private = FakeUploadSession([200, 200])
    monkeypatch.setattr(client, "request_log", lambda response: None)

    upload_id, width, height, duration, _ = client.video_rupload(video, tmp_path / "cover.jpg", to_album=to_album)

    (_, start_url, start_headers, _), (_, upload_url, upload_headers, body) = client.private.sent
    params = json.loads(start_headers["X-Instagram-Rupload-Params"])
    assert start_url == upload_url and "/rupload_igvideo/" in upload_url
    assert (params["is_threads"], params["media_type"], params["upload_id"]) == ("1", "2", upload_id)
    assert (params.get("is_sidecar"), params["upload_media_duration_ms"]) == ("1" if to_album else None, "3520")
    assert (body, upload_headers["X-Entity-Type"], (width, height, duration)) == (b"video-bytes", "video/mp4", (544, 428, 3.52))


@pytest.mark.parametrize("username", ["threads_user", "other_user"])
def test_instagrapi_client_signs_with_the_usdid_key_derived_from_the_username(username):
    settings = usdid_settings_for_username(username)
    client = ThreadsInstagrapiClient()

    client.set_usdid_settings(settings)
    header = client.usdid_header()

    assert settings == usdid_settings_for_username(username.upper())
    assert client._usdid_key_id() == settings["kid"]
    assert header.startswith(f"{settings['usdid']}.") and len(header.split(".")) == 3
    assert settings["private_key"] != usdid_settings_for_username(f"{username}_2")["private_key"]


def test_instagrapi_client_raises_when_threads_refuses_the_video_upload(monkeypatch, tmp_path):
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"video-bytes")
    monkeypatch.setattr(mobile_client_module, "read_video_metadata_with_fallback", lambda path: type("Metadata", (), {"width": 544, "height": 428, "duration": 3.52})())
    monkeypatch.setattr(ThreadsInstagrapiClient, "user_id", 47364922166)
    client = ThreadsInstagrapiClient()
    client.private = FakeUploadSession([200, 400])
    monkeypatch.setattr(client, "request_log", lambda response: None)

    with pytest.raises(ClientError):
        client.video_rupload(video, tmp_path / "cover.jpg")

class UsdidThenSuccessInstagrapi(FakeInstagrapi):
    def __init__(self):
        super().__init__()
        self.login_attempts = 0
        self.devices_used = []
        self.android_device_ids_used = []
        self.usdid_regenerated = 0

    def set_device(self, device, reset=False):
        self.device_settings = dict(DEVICE)
        self.device_settings.update(device)
        if reset:
            self.android_device_id = f"android-{self.usdid_regenerated}-reset"

    def usdid_generate(self, force=False):
        self.usdid_regenerated += 1
        return "usdid-new"

    def login(self, username, password, verification_code=""):
        self.login_attempts += 1
        self.devices_used.append(self.device_settings.get("model"))
        self.android_device_ids_used.append(self.android_device_id)
        if self.login_attempts == 1:
            raise ClientGraphqlError("[{'summary': 'Pendaftaran USDID Gagal', 'path': ['usdid_registration']}]")
        self.authorization = "Bearer IGT:2:token"
        return True


@pytest.mark.asyncio
async def test_login_tries_the_derived_device_first_and_retries_once_on_a_new_device_when_usdid_is_rejected():
    fake = UsdidThenSuccessInstagrapi()
    client = make_client(fake)

    settings = await client.login("threads_user", "secret", "", "", retry_device_registration=True)

    assert settings["authorization_data"] == {"sessionid": "s"}
    assert fake.login_attempts == 2
    assert fake.devices_used[0] == device_for_username("threads_user")["model"]
    assert fake.android_device_ids_used[0] == uuids_for_username("threads_user")["android_device_id"]
    assert fake.android_device_ids_used[1].endswith("reset")
    assert fake.usdid_regenerated == 1


@pytest.mark.asyncio
async def test_login_does_not_retry_usdid_by_default():
    fake = UsdidThenSuccessInstagrapi()
    client = make_client(fake)

    with pytest.raises(ThreadsMobileActionFailed) as error_info:
        await client.login("threads_user", "secret", "", "")

    assert error_info.value.reason == "device_registration_failed"
    assert fake.login_attempts == 1


@pytest.mark.asyncio
async def test_login_reports_device_registration_failed_when_the_retry_also_fails():
    class AlwaysUsdid(UsdidThenSuccessInstagrapi):
        def login(self, username, password, verification_code=""):
            self.login_attempts += 1
            raise ClientGraphqlError("[{'path': ['usdid_registration']}]")

    fake = AlwaysUsdid()
    client = make_client(fake)

    with pytest.raises(ThreadsMobileActionFailed) as error_info:
        await client.login("threads_user", "secret", "", "", retry_device_registration=True)

    assert error_info.value.reason == "device_registration_failed"
    assert fake.login_attempts == 2


@pytest.mark.asyncio
async def test_get_timeline_keeps_the_liked_and_following_state_when_the_feed_has_it():
    page = {
        "feed_items": [
            {
                "thread_items": [
                    {"post": {"pk": 111, "code": "AAA", "has_liked": True, "user": {"pk": 1, "username": "alice", "friendship_status": {"following": True}}}},
                    {"post": {"pk": 222, "code": "BBB", "has_liked": "yes", "user": {"pk": 2, "username": "bob", "friendship_status": {}}}},
                ]
            }
        ],
    }

    timeline = await make_client(FakeInstagrapi([page])).get_timeline()

    assert [(post["has_liked"], post["following"]) for post in timeline["posts"]] == [(True, True), (None, None)]


@pytest.mark.asyncio
async def test_follow_does_not_send_a_request_for_an_account_already_followed_or_requested():
    for friendship in ({"following": True, "outgoing_request": False}, {"following": False, "outgoing_request": True}):
        fake = FakeInstagrapi([{"status": "ok", "user": {"pk": 80416846241}}, {"status": "ok", **friendship}])

        follow = await make_client(fake).follow("onlyfaadz")

        assert follow.detail["already_following"] is True
        assert [endpoint for endpoint, _ in fake.requests] == ["users/onlyfaadz/usernameinfo/", "friendships/show/80416846241/"]


@pytest.mark.asyncio
async def test_view_post_returns_the_target_post_and_its_replies():
    response = thread_with({"code": "B1LbfVPlwIA", "has_liked": False, "user": {"pk": 9, "username": "author"}}, ancestors=[{"pk": 1, "code": "ROOT"}])
    response["reply_threads"] = [
        {"thread_items": [{"post": {"pk": 333, "code": "CCC", "user": {"pk": 3, "username": "carol"}}}]},
        {"thread_items": [{"post": {"user": {"username": "no_code"}}}]},
    ]
    steps = []
    fake = FakeInstagrapi([response])

    viewed = await make_client(fake).view_post(POST_URL, steps.append)

    assert viewed["post"]["code"] == "B1LbfVPlwIA" and viewed["post"]["has_liked"] is False
    assert [reply["username"] for reply in viewed["replies"]] == ["carol"]
    assert fake.requests == [(f"text_feed/{MEDIA_ID}/replies/", None)]
    assert steps == ["view_post"]


@pytest.mark.asyncio
async def test_view_profile_reads_the_follow_state_and_the_profile_threads():
    fake = FakeInstagrapi([
        {"status": "ok", "user": {"pk": 42}},
        {"status": "ok", "following": False, "outgoing_request": True},
        {"status": "ok", "threads": [{"thread_items": [{"post": {"pk": 444, "code": "DDD", "user": {"pk": 42, "username": "dave"}}}]}]},
    ])

    profile = await make_client(fake).view_profile("dave")

    assert profile == {
        "user_id": "42",
        "username": "dave",
        "following": False,
        "requested": True,
        "posts": [{
            "post_url": "https://www.threads.com/@dave/post/DDD",
            "code": "DDD",
            "media_id": "444",
            "username": "dave",
            "user_id": "42",
            "has_liked": None,
            "following": None,
        }],
    }
    assert [endpoint for endpoint, _ in fake.requests] == ["users/dave/usernameinfo/", "friendships/show/42/", "text_feed/42/profile/"]


@pytest.mark.asyncio
async def test_get_notifications_reads_without_marking_them_seen():
    fake = FakeInstagrapi([{"status": "ok", "priority_stories": [{"pk": 0}], "new_stories": [{"pk": 1}], "old_stories": [{"pk": 2}, {"pk": 3}], "next_max_id": "next"}])

    notifications = await make_client(fake).get_notifications()

    assert notifications == {"count": 4, "next_max_id": "next"}
    assert fake.requests == [("text_feed/text_app_notifications/", None)]
    assert fake.request_params == [{"feed_type": "all", "mark_as_seen": "false", "timezone_offset": "25200"}]


@pytest.mark.asyncio
async def test_reads_map_a_blocked_account():
    with pytest.raises(ThreadsMobileAccountBlocked):
        await make_client(FakeInstagrapi([ChallengeRequired("challenge_required")])).get_notifications()


@pytest.mark.asyncio
async def test_get_timeline_reads_posts_wrapped_in_text_post_app_thread():
    page = {
        "feed_items": [
            {
                "text_post_app_thread": {
                    "thread_type": "thread",
                    "thread_items": [
                        {
                            "line_type": "none",
                            "post": {
                                "pk": 555,
                                "code": "EEE",
                                "has_liked": False,
                                "user": {"pk": 5, "username": "erin", "friendship_status": {"following": False, "followed_by": False}},
                            },
                        }
                    ],
                }
            },
            {"text_post_app_thread": {"thread_items": [{"post": {"pk": 666, "user": {"username": "no_code"}}}]}},
        ],
        "more_available": True,
        "next_max_id": "cursor-3",
    }

    timeline = await make_client(FakeInstagrapi([page])).get_timeline()

    assert timeline == {
        "posts": [{
            "post_url": "https://www.threads.com/@erin/post/EEE",
            "code": "EEE",
            "media_id": "555",
            "username": "erin",
            "user_id": "5",
            "has_liked": False,
            "following": False,
        }],
        "next_max_id": "cursor-3",
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error",
    [
        curl_exceptions.Timeout("Operation timed out"),
        curl_exceptions.ProxyError("proxy refused"),
        requests.exceptions.ReadTimeout("read timed out"),
    ],
)
async def test_transport_timeouts_are_network_failures(error):
    with pytest.raises(ThreadsMobileActionFailed) as raised:
        await make_client(FakeInstagrapi([error])).get_timeline()

    assert raised.value.reason == "network"


@pytest.mark.asyncio
async def test_login_transport_timeout_is_a_network_failure():
    fake = FakeInstagrapi(login_error=curl_exceptions.Timeout("Operation timed out"))

    with pytest.raises(ThreadsMobileActionFailed) as raised:
        await make_client(fake).login("threads_user", "password", "", "")

    assert raised.value.reason == "network"


POSTED = {"status": "ok", "media": {"code": "DgSBDnqkgbV", "user": {"username": "threads_user"}}}


@pytest.fixture
def fake_video_cover(monkeypatch, tmp_path):
    def video_cover(video, directory):
        cover = tmp_path / f"{video.stem}.cover.jpg"
        cover.write_bytes(b"cover")
        return cover

    monkeypatch.setattr(mobile_client_module, "video_cover", video_cover)


def image_files(tmp_path, *names):
    paths = []
    for name in names:
        path = tmp_path / name
        path.write_bytes(b"image")
        paths.append(str(path))
    return paths


@pytest.mark.asyncio
async def test_post_with_one_image_uploads_it_and_configures_a_feed_post(tmp_path):
    fake = FakeInstagrapi([POSTED])
    fake.upload_responses = ["1765000000001"]
    steps = []

    result = await make_client(fake).post("Pagi!", steps.append, image_files(tmp_path, "photo.jpg"))

    endpoint, data = fake.requests[0]
    assert result.output == "https://www.threads.com/@threads_user/post/DgSBDnqkgbV"
    assert fake.uploads == [("photo.jpg", False)]
    assert endpoint == "media/configure_text_post_app_feed/"
    assert (data["upload_id"], data["caption"], data["scene_capture_type"]) == ("1765000000001", "Pagi!", "")
    assert "publish_mode" not in data
    assert "upload_media" in steps


@pytest.mark.asyncio
async def test_post_with_several_images_configures_a_carousel_in_order(tmp_path):
    fake = FakeInstagrapi([POSTED])
    fake.upload_responses = ["1765000000001", "1765000000002"]

    await make_client(fake).post("Pagi!", media_paths=image_files(tmp_path, "first.png", "second.webp"))

    endpoint, data = fake.requests[0]
    assert fake.uploads == [("first.png", True), ("second.webp", True)]
    assert endpoint == "media/configure_text_post_app_sidecar/"
    assert [child["upload_id"] for child in data["children_metadata"]] == ["1765000000001", "1765000000002"]
    assert data["client_sidecar_id"] and "publish_mode" not in data


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "names",
    [("animation.gif",), ("clip.mov",), ("no_extension",), tuple(f"photo{index}.jpg" for index in range(21))],
)
async def test_post_rejects_invalid_media_before_any_request(tmp_path, names):
    fake = FakeInstagrapi([POSTED])

    with pytest.raises(ThreadsMobileActionFailed):
        await make_client(fake).post("Pagi!", media_paths=image_files(tmp_path, *names))

    assert fake.uploads == [] and fake.requests == []


@pytest.mark.asyncio
async def test_post_rejects_a_missing_image_file(tmp_path):
    fake = FakeInstagrapi([POSTED])

    with pytest.raises(ThreadsMobileActionFailed):
        await make_client(fake).post("Pagi!", media_paths=[str(tmp_path / "missing.jpg")])

    assert fake.uploads == [] and fake.requests == []


@pytest.mark.asyncio
async def test_post_does_not_configure_when_an_upload_fails(tmp_path):
    fake = FakeInstagrapi([POSTED])
    fake.upload_responses = [PhotoNotUpload("upload failed")]

    with pytest.raises(ThreadsMobileActionFailed):
        await make_client(fake).post("Pagi!", media_paths=image_files(tmp_path, "photo.jpg"))

    assert fake.requests == []


@pytest.mark.asyncio
async def test_post_with_one_video_finishes_the_upload_and_configures_a_video_post(tmp_path, fake_video_cover):
    fake = FakeInstagrapi([{"status": "ok"}, POSTED])
    fake.upload_responses = ["1765000000001"]

    await make_client(fake).post("Pagi!", media_paths=image_files(tmp_path, "clip.mp4"))

    (finish_endpoint, finish_data), (endpoint, data) = fake.requests
    assert fake.uploads == [("clip.mp4", False), ("cover", "1765000000001", False)]
    assert finish_endpoint == "media/upload_finish/?video=1"
    assert (finish_data["upload_id"], finish_data["length"], finish_data["source_type"]) == ("1765000000001", 3.52, "4")
    assert endpoint == "media/configure_text_post_app_feed/?video=1"
    assert (data["upload_id"], data["length"], data["poster_frame_index"]) == ("1765000000001", 3.52, 0)
    assert data["clips"] == [{"length": 3.52, "source_type": "4"}]
    assert data["extra"] == {"source_width": 544, "source_height": 428}


@pytest.mark.asyncio
async def test_post_with_images_and_videos_keeps_their_order_in_the_carousel(tmp_path, fake_video_cover):
    fake = FakeInstagrapi([{"status": "ok"}, POSTED])
    fake.upload_responses = ["1765000000001", "1765000000002"]

    await make_client(fake).post("Pagi!", media_paths=image_files(tmp_path, "clip.mp4", "photo.jpg"))

    endpoint, data = fake.requests[1]
    assert fake.uploads[1] == ("cover", "1765000000001", True)
    children = data["children_metadata"]
    assert endpoint == "media/configure_text_post_app_sidecar/"
    assert [child["upload_id"] for child in children] == ["1765000000001", "1765000000002"]
    assert (children[0]["length"], "length" in children[1]) == (3.52, False)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("names", "expected_requests"),
    [(("clip.mp4",), 4), (("photo.jpg",), 1)],
)
async def test_post_retries_only_while_a_video_is_transcoding(tmp_path, fake_video_cover, names, expected_requests):
    transcoding = ClientError("Transcode not finished yet.")
    responses = [transcoding, {"status": "ok"}, transcoding, POSTED] if names == ("clip.mp4",) else [transcoding, POSTED]
    fake = FakeInstagrapi(responses)
    fake.upload_responses = ["1765000000001"]

    post = make_client(fake).post("Pagi!", media_paths=image_files(tmp_path, *names))

    if expected_requests == 1:
        with pytest.raises(ThreadsMobileActionFailed):
            await post
    else:
        result = await post
        assert result.output == "https://www.threads.com/@threads_user/post/DgSBDnqkgbV"
    assert len(fake.requests) == expected_requests
