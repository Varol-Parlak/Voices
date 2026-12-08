"""Open a Flask test client with the same launch token as the browser."""

import re


def launch_token(html):
    match = re.search(r'<meta name="voices-token" content="([\w-]+)">', html)
    if not match:
        raise AssertionError("Voices did not include a launch token.")
    return match[1]


def web_client(app):
    client = app.test_client()
    client.environ_base["HTTP_X_VOICES_TOKEN"] = launch_token(client.get("/").get_data(as_text=True))
    return client
