"""Llamadas internas de la webapp a la app de data entry (Docker en este mismo equipo).

Las rutas /internal/cmt/* del data entry no usan sesión de usuario: piden un token Bearer
firmado con CMT_SSO_SECRET (mismo valor en ambos .env), con salt "cmt-export", un alcance
(`scope`) y 60 segundos de vida.
"""

import json
import os
import urllib.error
import urllib.request

def _data_entry_url():
    """Variable de entorno o .env de la webapp (Apollo puede estar en otra máquina: su IP de Tailscale)."""
    import dentry_auth
    return (dentry_auth.env_value("DATA_ENTRY_INTERNAL_URL") or "http://127.0.0.1:5500").rstrip("/")


EXPORT_SALT = "cmt-export"


class NotFound(RuntimeError):
    """El data entry respondió 404 (p. ej. una versión sin esa ruta interna)."""


def request(path, scope, method="GET", timeout=30, body=None, with_headers=False):
    """Bytes de la respuesta de `path` en el data entry (con `body`, se manda como JSON); con
    `with_headers`, (bytes, headers). Lanza RuntimeError con un mensaje legible."""
    from itsdangerous import URLSafeTimedSerializer

    import dentry_auth

    secret = dentry_auth.env_value(dentry_auth.SSO_ENV_KEY)
    if not secret:
        raise RuntimeError(f"Falta {dentry_auth.SSO_ENV_KEY} en el .env de la webapp.")
    token = URLSafeTimedSerializer(secret, salt=EXPORT_SALT).dumps({"scope": scope})
    headers = {"Authorization": f"Bearer {token}"}
    data = b"" if method == "POST" else None
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    base = _data_entry_url()   # read on every call: a .env change applies without restarting
    req = urllib.request.Request(f"{base}{path}", method=method, data=data, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            return (response.read(), response.headers) if with_headers else response.read()
    except urllib.error.HTTPError as error:
        try:   # our own refusals carry {"message": ...}
            message = json.loads(error.read() or b"{}").get("message")
        except (ValueError, AttributeError, OSError):
            message = None
        if message and error.code in (400, 409):
            raise RuntimeError(message) from error
        hint = " (¿el data entry tiene la versión con las rutas internas? Hay que reconstruirlo.)" if error.code in (403, 404) else ""
        raise (NotFound if error.code == 404 else RuntimeError)(f"El data entry respondió {error.code}{hint}") from error
    except (urllib.error.URLError, OSError) as error:
        raise RuntimeError(f"No se pudo conectar con el data entry en {base}: {error}") from error
