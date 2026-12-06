"""Debug section: developer tools shown only when ``webui_debug_tools`` is enabled."""

import ast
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


# Names that let later code rebind or mutate ``config`` without naming it directly.
_DYNAMIC_NAMES = frozenset({"globals", "locals", "vars", "exec", "eval", "setattr", "__import__", "importlib"})
# Attributes that reach ``config`` through a module, e.g. ``sys.modules[__name__].config``.
_DYNAMIC_ATTRIBUTES = frozenset({"config", "modules", "__dict__"})


def _only_literal_config_sets_debug_tools(source: str) -> bool:
    """Return True when nothing besides the literal ``config`` dict can change the setting.

    The WebUI reads config.py with ``ast.literal_eval`` and never executes it, but
    the uploader imports (executes) it, so a later statement such as
    ``config["DEFAULT"]["webui_debug_tools"] = False`` would make the two disagree.
    Rather than run user code here, fail closed: if any other top-level statement
    touches ``config`` (by name, attribute or string), names the key, uses a
    dynamic namespace helper or star-imports, the debug tools stay off.
    """
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return False
    literal_seen = False
    for statement in tree.body:
        if not literal_seen:
            target = None
            if isinstance(statement, ast.Assign) and len(statement.targets) == 1:
                target = statement.targets[0]
            elif isinstance(statement, ast.AnnAssign):
                target = statement.target
            if isinstance(target, ast.Name) and target.id == "config" and isinstance(statement.value, ast.Dict):
                literal_seen = True
                continue
        for node in ast.walk(statement):
            if isinstance(node, ast.Name) and (node.id == "config" or node.id in _DYNAMIC_NAMES):
                return False
            if isinstance(node, ast.Attribute) and node.attr in _DYNAMIC_ATTRIBUTES:
                return False
            # "config" as a string reaches it through getattr; the key named in one string is a direct edit
            if isinstance(node, ast.Constant) and node.value in ("webui_debug_tools", "config"):
                return False
            if isinstance(node, ast.alias) and (node.name == "*" or (node.asname or node.name) == "config"):
                return False
    return literal_seen


def debug_tools_on() -> bool:
    """Read the setting from the saved config, so toggling it needs no restart."""
    config_path = context_mod.STATE_DIR / "data" / "config.py"
    try:
        config: Any = config_store_mod._load_config_from_file(config_path) or {}
        if not debug_tools_enabled(config):
            return False
        return _only_literal_config_sets_debug_tools(config_path.read_text(encoding="utf-8"))
    except Exception:
        return False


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
