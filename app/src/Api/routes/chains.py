import json
import tempfile
import zipfile

from flask import Blueprint, current_app, jsonify, request, send_file

from app.src.Database import core as db, workflows

from ..constants import OUTPUT_ROOT, UPLOAD_ROOT
from ..services.batch_tasks import get_batch_status, get_output_files
from ..services.chain_tasks import create_dag_chain, create_linear_chain
from ..services.real_ip import resolve_request_client_ip
from ..services.workflow_retry import RETRY_MODES, reset_workflow

bp = Blueprint("api_chains", __name__)


@bp.get("/api/chains/pool-status")
def pool_status():
    return jsonify(db.get_workflow_pool_status())


@bp.post("/api/chains")
def create_task_chain():
    multi_files = request.files.getlist("files")
    multi_node_ids = request.form.getlist("file_node_ids")
    if multi_files or multi_node_ids:
        if not multi_files or len(multi_files) != len(multi_node_ids):
            return jsonify(error="多输入文件与输入节点编号数量不匹配"), 400
        uploads = {}
        for node_id, item in zip(multi_node_ids, multi_files):
            clean_id = str(node_id or "").strip()
            if not clean_id or clean_id in uploads:
                return jsonify(error="输入节点编号无效或重复"), 400
            if not item or not item.filename:
                return jsonify(error=f"输入节点 {clean_id} 缺少文件"), 400
            uploads[clean_id] = item
        upload = uploads
    else:
        upload = request.files.get("file")
        if not upload or not upload.filename:
            return jsonify(error="请选择输入文件"), 400

    field = "graph" if "graph" in request.form else "steps"
    if isinstance(upload, dict) and field != "graph":
        return jsonify(error="多输入工作流必须使用 graph 模式提交"), 400
    try:
        definition = json.loads(request.form.get(field, ""))
    except ValueError:
        return jsonify(error=f"{field} 必须是合法的 JSON"), 400
    canvas = None
    if "canvas_snapshot" in request.form:
        try:
            canvas = json.loads(request.form["canvas_snapshot"])
        except ValueError:
            return jsonify(error="canvas_snapshot 必须是合法的 JSON"), 400
        if not isinstance(canvas, dict):
            return jsonify(error="canvas_snapshot 必须是对象"), 400

    create = create_dag_chain if field == "graph" else create_linear_chain
    try:
        result, err = create(upload, definition, resolve_request_client_ip(request),
                             OUTPUT_ROOT, UPLOAD_ROOT, current_app.logger, canvas_snapshot=canvas)
    except db.BatchIdPoolExhausted as exc:
        return jsonify(
            error_code="workflow_id_pool_exhausted",
            error=f"工作流编号已满（{exc.capacity}/{exc.capacity}），请前往管理中心删除不再需要的工作流后重试。",
            capacity=exc.capacity, available=0, range_start=exc.range_start, range_end=exc.range_end,
        ), 409
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    if err:
        return jsonify(error=err), 400
    return jsonify(result), 201


@bp.get("/api/chains/<chain_id>/canvas")
def canvas(chain_id):
    result = get_batch_status(chain_id, include_canvas=True, output_root=OUTPUT_ROOT)
    if not result:
        return jsonify(error="未找到该工作流"), 404
    return jsonify(result)


@bp.post("/api/chains/<chain_id>/retry")
def retry_chain(chain_id):
    body = request.get_json(silent=True)
    if not isinstance(body, dict) or body.get("mode") not in RETRY_MODES:
        return jsonify(error="重试模式必须为 retry_failed 或 rerun。"), 400
    if "run_id" in body and (not isinstance(body["run_id"], str) or not body["run_id"]):
        return jsonify(error="运行标识必须为非空字符串。"), 400
    try:
        if not reset_workflow(chain_id, body["mode"], body.get("run_id")):
            return jsonify(error="未找到该工作流。"), 404
    except workflows.WorkflowConflict as exc:
        return jsonify(error=str(exc)), 409

    result = get_batch_status(chain_id, output_root=OUTPUT_ROOT)
    if not result:
        return jsonify(error="工作流已被删除。"), 404
    if body.get("run_id") and result.get("run_id") != body["run_id"]:
        return jsonify(error="工作流运行标识已变化，请刷新页面。"), 409
    socketio = current_app.extensions.get("socketio")
    if socketio is not None:
        socketio.emit("frame", result, to=chain_id)
    return jsonify(result)


@bp.put("/api/chains/<chain_id>/layout")
def save_layout(chain_id):
    body = request.get_json(silent=True)
    layout = body.get("layout") if isinstance(body, dict) else None
    if (not isinstance(layout, dict) or set(layout) != {"positions", "viewport"}
            or not all(isinstance(value, dict) for value in layout.values())):
        return jsonify(error="布局必须包含 positions 和 viewport 对象"), 400
    if not isinstance(body.get("run_id"), str) or type(body.get("revision")) is not int:
        return jsonify(error="请提供运行标识和布局版本"), 400
    try:
        result = workflows.save_layout(chain_id, body["run_id"], layout, body["revision"])
    except workflows.WorkflowConflict as exc:
        return jsonify(error=str(exc)), 409
    except ValueError:
        return jsonify(error="布局包含无效的 JSON 值"), 400
    if result is None:
        return jsonify(error="未找到该工作流的快照"), 404
    return jsonify(result)


@bp.get("/api/chains/<chain_id>/outputs/<node_id>/result")
def download_output(chain_id, node_id):
    files = get_output_files(chain_id, node_id, OUTPUT_ROOT)
    if files is None:
        return jsonify(error="未找到该工作流或输出节点"), 404
    if not files:
        return jsonify(error="该输出节点暂无可下载的已完成产物"), 400
    if len(files) == 1:
        return send_file(files[0][1], as_attachment=True)

    # 产物可能是大视频，使用随响应关闭的临时文件，不在内存里拼包。
    archive = tempfile.TemporaryFile()
    try:
        with zipfile.ZipFile(archive, "w") as zf:
            for task_id, path in files:
                zf.write(path, f"{task_id}_{path.name}")
        archive.seek(0)
        return send_file(archive, as_attachment=True, download_name=f"workflow_{chain_id}.zip")
    except Exception:
        archive.close()
        raise
