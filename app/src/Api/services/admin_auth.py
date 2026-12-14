def parse_admin_token(request):
    return ""


def get_admin_session(request):
    return {
        "session_id": "open",
        "expires_at": "",
        "client_ip": "",
    }, None
