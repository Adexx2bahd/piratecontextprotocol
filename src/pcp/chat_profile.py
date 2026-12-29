"""Additional sources attached to a single, revocable workspace read grant."""

from __future__ import annotations

import json
import secrets
from contextlib import closing

from pcp.identifiers import generate_cap, generate_seed, hash_cap
from pcp.storage import Storage

PREFIX = "/pcp/chat/v1"
SOURCES = ("files", "mac")


def create_profile(store: Storage, session, features, applications):
    """Persist configuration, not the public read key or device contents."""
    now = store.clock()
    tokens = {}
    expiry = min(session["expires"], now + 300)
    for name in SOURCES:
        if name in features:
            tokens[name] = generate_cap()
    if "actions" in features:
        tokens["executor"] = generate_cap()
    with closing(store._connect()) as db:
        db.execute("DELETE FROM chat_profiles WHERE expires<=?", (now,))
        db.execute(
            """INSERT INTO chat_profiles
               (request_id,grant_id,expires,features,applications,secret,snapshot,source_deadline,files,mac,executor)
               VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (
                session["request_id"],
                session["grant_id"],
                session["expires"],
                json.dumps(features),
                json.dumps(applications),
                secrets.token_bytes(32),
                generate_seed(),
                expiry,
                *(hash_cap(tokens[name]) if name in tokens else None for name in (*SOURCES, "executor")),
            ),
        )
    return tokens, expiry


def profile(store, request_id, grant_id=None):
    with closing(store._connect()) as db:
        row = db.execute(
            """SELECT p.* FROM chat_profiles p JOIN grants g ON g.id=p.grant_id
            WHERE request_id=? AND p.expires>? AND g.revoked=0 AND g.expires_at>?""",
            (request_id, store.clock(), store.clock()),
        ).fetchone()
        if row is None or (grant_id is not None and row["grant_id"] != grant_id):
            return None
        result = dict(row)
        for field in ("features", "applications"):
            result[field] = json.loads(row[field])
        return result


def claim(store, request_id, name, key):
    """Consume one owner-issued pairing key. A closed source cannot be rebound."""
    info = profile(store, request_id)
    if not info or name not in SOURCES or info["source_deadline"] <= store.clock():
        return None
    with closing(store._connect()) as db:
        changed = db.execute(
            f"UPDATE chat_profiles SET {name}=NULL WHERE request_id=? AND {name}=? AND source_deadline>?",
            (request_id, hash_cap(key), store.clock()),
        )
        return info if changed.rowcount else None


def app_grant(store, wid, gid):
    with closing(store._connect()) as db:
        grant = store._lookup_active_grant_by_id(db, gid, now_ts=store.clock())
    if (
        grant
        and grant.workspace_id == wid
        and grant.scope.app
        and grant.protocol_version == "0.5"
        and not grant.is_writable
        and "core.write" not in grant.modules
    ):
        return grant
    return None
