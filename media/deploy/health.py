"""Container-local readiness. Do not pass credentials in process arguments."""

import base64
import http.client
import json
import os


def check():
    token = base64.b64encode(
        ("admin:" + os.environ["TG2CLOUD_MEDIA_PASSWORD"]).encode()
    ).decode()
    conn = http.client.HTTPConnection("127.0.0.1", 17880, timeout=3)
    try:
        conn.request("GET", "/health", headers={"Authorization": "Basic " + token})
        result = conn.getresponse()
        return result.status == 200 and json.loads(result.read(128)) == {"ready": True}
    except (ValueError, OSError, http.client.HTTPException):
        return False
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(0 if check() else 1)
