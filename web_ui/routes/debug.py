"""Debug section: developer tools shown only when ``webui_debug_tools`` is enabled."""

import asyncio
from typing import Any

from src.debug_tools import check_release_name, debug_tools_enabled
from web_ui import config_store as config_store_mod
from web_ui import context as context_mod
from web_ui import security as security_mod
from web_ui.context import APP_VERSION
from web_ui.extensions import _rate_limit_key_func, limiter
from web_ui.flask_compat import Blueprint, Response, jsonify, redirect, render_template, url_for
from web_ui.request_utils import _request_json_dict
from web_ui.security import _ensure_csrf_token

bp = Blueprint("debug", __name__)


def debug_tools_on() -> bool:
    """Read the setting from the saved config, so toggling it needs no restart."""
    try:
        config: Any = config_store_mod._load_config_from_file(context_mod.STATE_DIR / "data" / "config.py") or {}
    except Exception:
        return False
    return debug_tools_enabled(config)


def _api_request_error() -> Any:
    if not security_mod._is_authenticated() or security_mod._get_bearer_from_header():
        return jsonify({"success": False, "error": "Authentication required (web session)"}), 401
    if not security_mod._verify_csrf_header() or not security_mod._verify_same_origin():
        return jsonify({"success": False, "error": "CSRF/Origin validation failed"}), 403
    if not debug_tools_on():
        return jsonify({"success": False, "error": "Debug tools are disabled"}), 404
    return None


@bp.route("/debug")
def debug_page():
    """Serve the Debug section."""
    if not security_mod._is_authenticated():
        return redirect(url_for("pages.login_page"))
    if not debug_tools_on():
        return Response("Not found", status=404, mimetype="text/plain")
    return render_template("debug.html", app_version=APP_VERSION, csrf_token=_ensure_csrf_token())


@bp.route("/api/debug/name_check", methods=["POST"])
@limiter.limit("120 per minute", key_func=_rate_limit_key_func, override_defaults=True)
def name_check_api():
    """Show how UA reads a release name."""
    error = _api_request_error()
    if error is not None:
        return error
    name = str(_request_json_dict().get("name") or "")
    try:
        result = asyncio.run(check_release_name(name))
    except ValueError as exc:
        return jsonify({"success": False, "error": str(exc)}), 400
    return jsonify({"success": True, **result})
