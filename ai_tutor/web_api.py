"""HTTP-independent routes shared by the local server and Cloudflare."""

from datetime import date

from .service import AgentService


def api_result(body, status=200, content_type=None):
    return body, status, content_type


def get_api(service: AgentService, path: str, query: dict):
    if path == "/api/study":
        return api_result(service.study.snapshot(query.get("today", date.today().isoformat())))
    if path == "/api/study/export":
        return api_result(service.study.export())
    if path == "/api/health":
        return api_result(service.health())
    if path == "/api/models":
        return api_result({"models": service.models()})
    if path == "/api/routes":
        return api_result({"routes": service.routes()})
    if path == "/api/modules":
        return api_result({"modules": service.modules(),
                         "methodology": service.prompt_library()["methodology"]})
    if path == "/api/prompts":
        return api_result(service.prompt_library(module=query.get("module") or None))
    if path == "/api/detect":
        return api_result(service.detect(query.get("q", "")))
    if path == "/api/sessions":
        return api_result({"sessions": service.list_sessions(limit=int(query.get("limit", 50)))})
    if path.startswith("/api/session/"):
        session = service.get_session(path.split("/")[-1])
        if session is None:
            return api_result({"error": "会话不存在"}, 404)
        else:
            return api_result(session)
    if path == "/api/evals":
        return api_result({"runs": service.eval_runs(kind=query.get("kind") or None,
                                                        limit=int(query.get("limit", 20)))})
    if path == "/api/risk/records":
        return api_result({"records": service.risk_records(case_id=query.get("case_id") or None,
                                                              limit=int(query.get("limit", 100)))})
    if path == "/api/report":
        return api_result(service.report(limit=int(query.get("limit", 10))),
                        content_type="text/markdown; charset=utf-8")
    return api_result({"error": f"未知路径 {path}"}, 404)


def post_api(service: AgentService, path: str, payload: dict):
    today = payload.get("today", date.today().isoformat())
    study = service.study
    if path == "/api/study/course":
        return api_result(study.save_course(payload, payload.get("id")))
    if path == "/api/study/archive":
        return api_result(study.archive_course(payload.get("course_id"), payload.get("archived")))
    if path == "/api/study/course/delete":
        # 删除课程会连带清空它的任务、卡片与自评；必须显式带 confirm=true
        return api_result(study.delete_course(payload.get("course_id"),
                                            bool(payload.get("confirm"))))
    if path == "/api/study/plan":
        return api_result(study.plan(payload.get("course_id"), today))
    if path == "/api/study/task":
        return api_result(study.add_task(payload))
    if path == "/api/study/task/update":
        return api_result(study.update_task(payload.get("id"), {k: v for k, v in payload.items() if k != "id"}))
    if path == "/api/study/task/delete":
        return api_result(study.delete_task(payload.get("id")))
    if path == "/api/study/note":
        return api_result(study.add_note(payload, today))
    if path == "/api/study/note/update":
        return api_result(study.edit_note(payload.get("id"), payload))
    if path == "/api/study/note/delete":
        return api_result(study.delete_note(payload.get("id")))
    if path == "/api/study/review":
        return api_result(study.review(payload.get("note_id"), payload.get("rating"), today))
    if path == "/api/ask":
        question = str(payload.get("question", "")).strip()
        images = payload.get("images") or payload.get("image") or None
        if isinstance(images, str):
            images = [images] if images else None
        if not question and not images:
            return api_result({"error": "question 与 images 不能同时为空"}, 400)
        result = service.ask(
            question,
            module=payload.get("module", "auto"),
            model=payload.get("model") or None,
            session_id=payload.get("session_id") or None,
            use_router=bool(payload.get("use_router")),
            temperature=payload.get("temperature"),
            images=images,
            subject=payload.get("subject", ""),
            course_id=payload.get("course_id") or None,
            days=int(payload.get("days", 5) or 5),
            student_answer=payload.get("student_answer", ""),
            answers=payload.get("answers", ""),
            stage=payload.get("stage", "auto"),
            level=payload.get("level", "零基础"),
            student_reply=payload.get("student_reply", ""),
            scenario=payload.get("scenario", ""),
            round_index=int(payload.get("round_index", 0) or 0),
        )
        return api_result(result)
    if path == "/api/ablate":
        # 评测层接口：提示词消融对照（前端不暴露入口）
        question = str(payload.get("question", "")).strip()
        if not question:
            return api_result({"error": "question 不能为空"}, 400)
        return api_result(service.compare(
            question, module=payload.get("module", "auto"),
            model=payload.get("model") or None,
            use_router=bool(payload.get("use_router"))))
    if path == "/api/risk":
        result = service.run_risk(
            kind=payload.get("kind", "pair"),
            model=payload.get("model") or None,
            rounds=int(payload.get("rounds", 3) or 3),
            models=payload.get("models") or None,
        )
        return api_result(result)
    if path == "/api/session":
        return api_result(service.create_session(
            title=payload.get("title", ""), subject=payload.get("subject", ""),
            module=payload.get("module", "")))
    return api_result({"error": f"未知路径 {path}"}, 404)
