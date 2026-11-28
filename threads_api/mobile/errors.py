class ThreadsMobileError(Exception):
    pass


class ThreadsMobileLoginFailed(ThreadsMobileError):
    pass


class ThreadsMobileSessionRejected(ThreadsMobileError):
    pass


class ThreadsMobileAccountBlocked(ThreadsMobileError):
    pass


class ThreadsMobileActionFailed(ThreadsMobileError):
    pass
