"""Finds out if a form was sent twice, for example with a double tap."""

import hashlib
import json
import secrets

from flask import request


def new_key() -> str:
    """The hidden value of a fresh form. Two equal things added one after the other are not the same."""
    return secrets.token_hex(16)


def form_key() -> str:
    """The same for a form that was sent twice, and different for everything else."""
    if not request.form.get("once"):
        return secrets.token_hex(32)
    sent = sorted(
        (name, text) for name, text in request.form.items(multi=True) if name != "csrf_token"
    )
    return hashlib.sha256(json.dumps(sent).encode()).hexdigest()
