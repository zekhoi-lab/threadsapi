import json

import pytest
from instagrapi.exceptions import BadPassword, ChallengeRequired, FeedbackRequired, LoginRequired, PleaseWaitFewMinutes

from threads_api.mobile import (
    THREADS_APP_ID,
    ThreadsInstagrapiClient,
    ThreadsMobileAccountBlocked,
    ThreadsMobileActionFailed,
    ThreadsMobileClient,
    ThreadsMobileLoginFailed,
    ThreadsMobileSessionRejected,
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


def thread_with(post):
    return {"status": "ok", "containing_thread": {"thread_items": [{"post": post}]}}


class FakeInstagrapi:
    def __init__(self, responses=None, login_error=None):
        self.responses = list(responses or [])
        self.login_error = login_error
        self.requests = []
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

    def set_device(self, device):
        self.device_settings.update(device)

    def set_app(self, app):
        self.device_settings.update(app)

    def totp_generate_code(self, key):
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

    def private_request(self, endpoint, data=None):
        self.requests.append((endpoint, data))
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
    assert fake.user_agent.startswith("Barcelona 458.0.0.0.109 Android (34/14;")
    assert fake.user_agent.endswith("id_ID; 512807025)")
    assert fake.device_settings["bloks_versioning_id"].startswith("65a59e2c")
    assert (fake.proxy, fake.login_code) == ("http://proxy.example:5000", "123456")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("login_error", "expected_error"),
    [
        (BadPassword("bad password"), ThreadsMobileLoginFailed),
        (ChallengeRequired("challenge"), ThreadsMobileAccountBlocked),
    ],
)
async def test_login_maps_instagrapi_errors(login_error, expected_error):
    client = make_client(FakeInstagrapi(login_error=login_error))

    with pytest.raises(expected_error):
        await client.login("threads_user", "secret", "", "")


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
async def test_reply_sends_the_reply_post_and_returns_its_url():
    fake = FakeInstagrapi([thread_with({}), {"status": "ok", "media": {"code": "DgSBDnqkgbV", "user": {"username": "threads_user"}}}])

    result = await make_client(fake).reply(POST_URL, "Mantap!")

    endpoint, data = fake.requests[1]
    assert result.output == "https://www.threads.com/@threads_user/post/DgSBDnqkgbV"
    assert endpoint == "media/configure_text_only_post/"
    assert json.loads(data["text_post_app_info"])["reply_id"] == MEDIA_ID
    assert (data["caption"], data["publish_mode"]) == ("Mantap!", "text_post")


@pytest.mark.asyncio
async def test_repost_and_follow_check_the_response():
    fake = FakeInstagrapi([
        thread_with({}),
        {"status": "ok", "repost_id": 1},
        {"status": "ok", "user": {"pk": 80416846241}},
        {"status": "ok", "friendship_status": {"following": True}},
    ])
    client = make_client(fake)

    repost = await client.repost(POST_URL)
    follow = await client.follow("onlyfaadz")

    assert repost.detail == {"repost_id": "1"} and fake.requests[1][0] == "repost/create_repost/"
    assert follow.detail == {"following": True, "requested": False}
    assert fake.requests[3][0] == "friendships/create/80416846241/"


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
