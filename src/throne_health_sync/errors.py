"""Only locally authored messages may cross the CLI error boundary."""


class SafeError(Exception):
    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(message)


def invalid(message="Provider data does not match the supported schema."):
    return SafeError("invalid_data", message)
