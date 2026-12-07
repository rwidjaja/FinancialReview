"""
routes_push.py — /api/push/** HTTP routes (Web Push), delegated from server.py.

    GET  /api/push/public-key   → {"public_key": <b64url VAPID key>, "available": bool}
    POST /api/push/subscribe    ← PushSubscription.toJSON()      → {"ok": true, "count": n}
    POST /api/push/unsubscribe  ← {"endpoint": "..."}            → {"ok": true, "removed": bool}
    POST /api/push/test         → sends a test notification to every subscription
    GET  /api/push/prefs        → {"prefs": {...}, "subscriptions": n, "available": bool}
    POST /api/push/prefs        ← partial prefs                  → {"prefs": {...}}

handle(handler) -> bool, same contract as routes_sim.handle.
"""

import json

import db_manager as _db
import push_notify as pn

_MAX_BODY = 16 * 1024


def handle(handler) -> bool:
    path = handler.path.split("?")[0].rstrip("/")
    meth = handler.command

    def send(code: int, obj) -> bool:
        body = json.dumps(obj).encode()
        handler.send_response(code)
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Cache-Control", "no-store")
        handler.send_header("Content-Length", str(len(body)))
        handler.end_headers()
        handler.wfile.write(body)
        return True

    def read_json():
        n = int(handler.headers.get("Content-Length", 0) or 0)
        if n > _MAX_BODY:
            raise ValueError("body too large")
        raw = handler.rfile.read(n) if n else b"{}"
        return json.loads(raw or b"{}")

    unavailable = {"error": "pywebpush is not installed on the server "
                            "(pip install -r server/requirements.txt)"}

    try:
        if path == "/api/push/public-key" and meth == "GET":
            if not pn.available():
                return send(503, unavailable)
            return send(200, {"public_key": pn.public_key(), "available": True})

        if path == "/api/push/prefs" and meth == "GET":
            return send(200, {"prefs": pn.get_prefs(),
                              "subscriptions": len(_db.push_subs_get_all()),
                              "available": pn.available()})

        if path == "/api/push/prefs" and meth == "POST":
            try:
                return send(200, {"prefs": pn.set_prefs(read_json())})
            except ValueError as e:
                return send(400, {"error": str(e)})

        if path == "/api/push/subscribe" and meth == "POST":
            sub = read_json()
            endpoint = sub.get("endpoint") if isinstance(sub, dict) else None
            keys = (sub.get("keys") or {}) if isinstance(sub, dict) else {}
            if (not isinstance(endpoint, str) or not endpoint.startswith("https://")
                    or len(endpoint) > 2048
                    or not isinstance(keys.get("p256dh"), str)
                    or not isinstance(keys.get("auth"), str)):
                return send(400, {"error": "invalid subscription"})
            _db.push_sub_upsert(endpoint, keys["p256dh"], keys["auth"],
                                handler.headers.get("User-Agent", ""))
            return send(200, {"ok": True, "count": len(_db.push_subs_get_all())})

        if path == "/api/push/unsubscribe" and meth == "POST":
            endpoint = (read_json() or {}).get("endpoint")
            if not isinstance(endpoint, str):
                return send(400, {"error": "endpoint required"})
            return send(200, {"ok": True, "removed": _db.push_sub_delete(endpoint)})

        if path == "/api/push/test" and meth == "POST":
            if not pn.available():
                return send(503, unavailable)
            if not _db.push_subs_get_all():
                return send(409, {"error": "no subscriptions — enable notifications first"})
            payload = pn.build_payload("FinancialReview test",
                                       "Notifications are working on this device.",
                                       "/?tab=settings", tag="test")
            # Synchronous on purpose (bounded by per-request timeouts) so the
            # UI can show what each push service answered.
            return send(200, pn.send_to_all(payload, ttl=600, urgency="high"))
    except json.JSONDecodeError:
        return send(400, {"error": "invalid JSON"})
    except Exception as e:
        return send(500, {"error": str(e)})

    return False
