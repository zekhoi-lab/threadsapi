from threads_api import reasons


class ThreadsMobileError(Exception):
    default_reason = reasons.ACTION_FAILED

    def __init__(self, message: str = "", reason: str = ""):
        super().__init__(message)
        self.reason = reason or self.default_reason


class ThreadsMobileLoginFailed(ThreadsMobileError):
    default_reason = reasons.WRONG_CREDENTIALS


class ThreadsMobileSessionRejected(ThreadsMobileError):
    default_reason = reasons.SESSION_EXPIRED


class ThreadsMobileAccountBlocked(ThreadsMobileError):
    default_reason = reasons.CHECKPOINT


class ThreadsMobileActionFailed(ThreadsMobileError):
    default_reason = reasons.ACTION_FAILED
