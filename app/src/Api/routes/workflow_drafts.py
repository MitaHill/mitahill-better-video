from uuid import UUID, uuid4

from flask import Blueprint, g, jsonify, request

from app.src.Database import workflows

bp = Blueprint("api_workflow_drafts", __name__)
COOKIE = "bv_draft_owner"


@bp.before_request
def identify_owner():
    token = request.cookies.get(COOKIE, "")
    try:
        owner = UUID(token)
        if owner.version != 4:
            raise ValueError
    except ValueError:
        owner = uuid4()
    g.draft_owner = str(owner)


@bp.after_request
def remember_owner(response):
    if request.cookies.get(COOKIE) != g.draft_owner:
        response.set_cookie(COOKIE, g.draft_owner, httponly=True, samesite="Lax",
                            secure=request.is_secure, max_age=365 * 86400, path="/api/workflow-drafts")
    response.cache_control.no_store = True
    return response


@bp.get("/api/workflow-drafts/current")
def current():
    return jsonify(draft=workflows.get_draft(g.draft_owner))


@bp.put("/api/workflow-drafts/current")
def save():
    body = request.get_json(silent=True)
    if not isinstance(body, dict) or not isinstance(body.get("graph"), dict):
        return jsonify(error="graph 必须是 JSON 对象"), 400
    revision = body.get("revision")
    source = body.get("source_batch_id")
    if revision is not None and type(revision) is not int:
        return jsonify(error="revision 必须是整数或空值"), 400
    if source is not None and not isinstance(source, str):
        return jsonify(error="source_batch_id 必须是字符串或空值"), 400
    try:
        return jsonify(workflows.save_draft(g.draft_owner, body["graph"], revision, source))
    except workflows.WorkflowConflict as exc:
        return jsonify(error=str(exc)), 409
    except ValueError:
        return jsonify(error="草稿包含无效的 JSON 值"), 400
