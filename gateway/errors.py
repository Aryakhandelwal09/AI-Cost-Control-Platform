"""OpenAI-style error bodies so client apps handle gateway errors like provider errors."""


class GatewayError(Exception):
    def __init__(self, status: int, code: str, message: str, headers: dict | None = None):
        self.status, self.code, self.message, self.headers = status, code, message, headers or {}


def error_body(code: str, message: str, type_: str | None = None) -> dict:
    return {"error": {"message": message, "type": type_ or code, "code": code}}
