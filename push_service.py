"""Web Push sans accès implicite à la base ni envoi au démarrage."""
import base64
import hashlib
import json
import math
from email.utils import parsedate_to_datetime
import os
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from py_vapid import Vapid02
from pywebpush import WebPusher, WebPushException
from requests import RequestException, Session
from requests.exceptions import SSLError


class InvalidSubscription(ValueError):
    pass


class PushConfigurationError(ValueError):
    pass


# Origines exactes uniquement. Ne jamais suivre une redirection avec les en-têtes VAPID.
PROVIDERS = frozenset({
    "fcm.googleapis.com", "web.push.apple.com", "updates.push.services.mozilla.com",
})


def _endpoint(value):
    if (not isinstance(value, str) or not value.isascii() or len(value) > 4096
            or re.search(r"[\x00-\x20\x7f\\#]", value)):
        raise InvalidSubscription("Endpoint invalide")
    parsed = urlsplit(value)
    if (parsed.scheme != "https" or parsed.netloc not in PROVIDERS
            or not parsed.path.strip("/") or value.startswith("https:////")):
        raise InvalidSubscription("Service push non pris en charge")
    return value


class _PushSession(Session):
    def __init__(self):
        super().__init__()
        self.trust_env = False

    def post(self, url, **kwargs):
        return super().post(_endpoint(url), **kwargs, allow_redirects=False)


def _key(value, size):
    if not isinstance(value, str) or len(value) > 90 or not re.fullmatch(r"[a-zA-Z0-9_-]+={0,2}", value):
        raise ValueError
    decoded = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    if len(decoded) != size:
        raise ValueError
    return decoded


def _validate(info):
    try:
        endpoint = _endpoint(info["endpoint"])
        public = info["keys"]["p256dh"]
        auth = info["keys"]["auth"]
        _key(auth, 16)
        ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), _key(public, 65))
        return {"endpoint": endpoint, "keys": {"p256dh": public, "auth": auth}}
    except (ValueError, KeyError, TypeError):
        raise InvalidSubscription("Abonnement push invalide ou non pris en charge") from None


@dataclass(frozen=True)
class PushResult:
    status: str
    code: str | None = None
    retry_after: int | None = None


def _retry_after(value: str) -> int | None:
    if re.fullmatch(r"[0-9]{1,9}", value):
        return int(value)
    if not value:
        return None
    try:
        until = parsedate_to_datetime(value)
        return max(0, math.ceil((until - datetime.now(timezone.utc)).total_seconds()))
    except (ValueError, TypeError, OverflowError):
        return None


def _result(response):
    status = response.status_code
    if 200 <= status < 300:
        return PushResult("accepted")
    code = f"HTTP_{status}"
    if status in (404, 410):
        return PushResult("gone", code)
    if status in (408, 429) or 500 <= status < 600:
        return PushResult("retry", code, _retry_after(response.headers.get("Retry-After", "")))
    return PushResult("failed", code)


class PushService:
    def __init__(self, vapid: Vapid02, cipher: Fernet, subject: str):
        self._vapid = vapid
        self._cipher = cipher
        self._subject = subject

    @property
    def public_key(self) -> str:
        raw = self._vapid.public_key.public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
        return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")

    @classmethod
    def from_env(cls):
        if os.getenv("WEB_PUSH_ENABLED", "").lower() != "true":
            return None
        try:
            path = Path(os.environ["WEB_PUSH_KEYS_FILE"])
            subject = os.environ["VAPID_SUBJECT"]
            if not path.is_absolute() or not re.fullmatch(r"mailto:[^@\s]+@[^@\s]+|https://[a-zA-Z0-9.-]+", subject):
                raise ValueError
            keys = json.loads(path.read_text(encoding="utf-8"))
            vapid = Vapid02.from_pem(keys["vapid_private"].encode("ascii"))
            if not isinstance(vapid.private_key.curve, ec.SECP256R1):
                raise ValueError
            return cls(vapid, Fernet(keys["encryption_key"]), subject)
        except (OSError, KeyError, ValueError, AttributeError, TypeError):
            raise PushConfigurationError("Configuration Web Push invalide") from None

    def protect(self, user_id: int, info: dict) -> tuple[bytes, bytes]:
        subscription = _validate(info)
        digest = hashlib.sha256(subscription["endpoint"].encode("ascii")).digest()
        data = json.dumps({"owner": user_id, "subscription": subscription}).encode()
        return digest, self._cipher.encrypt(data)

    def send(self, device, *, user_id: int, ttl: int, test: bool = False,
             kind: str | None = None, delivery_id: int | None = None,
             preview: tuple[str, str] | None = None) -> PushResult:
        """Appel bloquant à exécuter hors transaction et hors boucle asyncio."""
        payload = {"type": "test" if test else (kind or "notification")}
        if not test and delivery_id:
            payload["deliveryId"] = delivery_id
            if kind and preview:
                for key, value, limit in zip(("title", "body"), preview, (72, 180)):
                    clean = " ".join(value.split())
                    payload[key] = clean if len(clean) <= limit else clean[:limit - 1] + "…"
        if (device.user_id != user_id or not device.enabled or device.revoked_at is not None
                or type(ttl) is not int or ttl <= 0):
            return PushResult("cancelled")
        if device.expires_at is not None and device.expires_at <= datetime.now(timezone.utc):
            return PushResult("gone", "EXPIRED")
        try:
            data = json.loads(self._cipher.decrypt(device.subscription_encrypted))
            info = _validate(data["subscription"])
            digest = hashlib.sha256(info["endpoint"].encode("ascii")).digest()
            if data["owner"] != user_id or digest != device.endpoint_hash:
                return PushResult("failed", "SUBSCRIPTION_MISMATCH")
        except (InvalidToken, KeyError, ValueError, TypeError):
            return PushResult("failed", "INVALID_SUBSCRIPTION")

        try:
            origin = "https://" + urlsplit(info["endpoint"]).netloc
            headers = self._vapid.sign({"aud": origin, "sub": self._subject})
            with _PushSession() as session:
                response = WebPusher(info, requests_session=session).send(
                    json.dumps(payload, ensure_ascii=False),
                    headers=headers, ttl=min(ttl, 86400),
                    timeout=8, content_encoding="aes128gcm",
                )
                return _result(response)
        except SSLError:
            return PushResult("failed", "TLS")
        except RequestException:
            return PushResult("retry", "NETWORK")
        except (WebPushException, ValueError, TypeError):
            return PushResult("failed", "ENCODING")
