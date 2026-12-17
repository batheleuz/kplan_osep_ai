"""Routage HTTP d'après l'annuaire, avec des services simulés (httpx.MockTransport) ; sans RabbitMQ."""

import asyncio
import json
from pathlib import Path

import httpx
import pytest
from app.catalog import load_catalog
from app.config import Settings
from app.dispatch import Dispatcher, DispatchError, service_error

ROOT = Path(__file__).parent.parent
SECRET = "contenu-secret-du-payload"


def dispatcher(handler, **jobs) -> Dispatcher:
    settings = Settings(_env_file=None, jobs=jobs or {})
    catalog = load_catalog(ROOT / "services.yaml", {"REPORTING__API_KEY": "r" * 16})
    return Dispatcher(settings, catalog, http=httpx.AsyncClient(transport=httpx.MockTransport(handler)))


def run(handler, task, payload, **kwargs):
    async def go():
        d = dispatcher(handler)
        try:
            return await d.dispatch(task, payload, **kwargs)
        finally:
            await d.close()

    return asyncio.run(go())


def test_format_http_succes():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"markdown": "Texte", "entity": {"id": 42}})

    job = run(handler, "reporting.report", {"type": "executive_summary", "scope": "project", "id": 42})
    assert (job.status, job.service_status) == ("succeeded", 200)
    assert job.result == {"markdown": "Texte", "entity": {"id": 42}}
    request = seen[0]
    assert str(request.url) == "http://localhost:8003/v1/reports"
    assert json.loads(request.content) == {"type": "executive_summary", "scope": "project", "id": 42}  # tel quel
    assert request.headers["Authorization"] == "Bearer " + "r" * 16


@pytest.mark.parametrize(("status", "body", "error"), [
    (404, {"detail": "Projet introuvable."}, "Projet introuvable."),
    (400, {"detail": [{"loc": ["body", "id"], "msg": "x", "type": "int_parsing"}]},
     "Demande non conforme (champs : id)."),
    (500, None, "Le service a répondu HTTP 500."),
])
def test_format_http_echec(status, body, error):
    job = run(lambda _: httpx.Response(status, json=body), "reporting.warnings", {"id": 42})
    assert (job.status, job.service_status, job.error, job.result) == ("failed", status, error, None)


def test_task_reply_enveloppe():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen.append((str(request.url), body, request.headers))
        return httpx.Response(200, json={
            "job_id": body["job_id"], "task": "chat", "status": "succeeded", "result": {"answer": "ok"},
            "backend": "local", "model": "m",
        })

    job = run(handler, "chat", {"message": SECRET}, user_id="17")
    assert (job.status, job.result, job.model) == ("succeeded", {"answer": "ok"}, "m")
    url, body, headers = seen[0]
    assert url == "http://localhost:8001/v1/chat"
    assert (body["user_id"], body["external_allowed"], body["payload"]) == ("17", False, {"message": SECRET})
    assert "authorization" not in headers  # pas de jeton RAG défini


def test_refus_avant_envoi():
    def handler(_):
        raise AssertionError("aucun appel attendu")

    with pytest.raises(DispatchError) as e:
        run(handler, "reporting.inconnue", {})
    assert e.value.status_code == 422 and "reporting.report" in e.value.detail
    with pytest.raises(DispatchError, match="user_id"):
        run(handler, "chat", {"message": "x"})


def test_service_injoignable():
    def handler(request):
        raise httpx.ConnectError("refus", request=request)

    with pytest.raises(DispatchError) as e:
        run(handler, "reporting.warnings", {"id": 1})
    assert e.value.status_code == 503 and "reporting" in e.value.detail


def test_reponse_tardive_202_puis_resultat():
    async def go():
        async def handler(_):
            await asyncio.sleep(0.2)
            return httpx.Response(200, json={"ok": True})

        settings = Settings(_env_file=None, jobs={"wait_timeout_realtime_s": 0.05})
        catalog = load_catalog(ROOT / "services.yaml", {})
        d = Dispatcher(settings, catalog, http=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
        job = await d.dispatch("reporting.warnings", {"id": 1})
        assert job.status == "pending"  # warnings : pas de wait_s, délai de la classe temps réel
        await asyncio.wait_for(job.done.wait(), 2)
        assert (d.jobs.get(job.job_id).status, d.jobs.get(job.job_id).result) == ("succeeded", {"ok": True})
        await d.close()

    asyncio.run(go())


def test_audit_sans_payload(capsys):
    from app.audit import setup_audit_logging

    setup_audit_logging("INFO")
    run(lambda _: httpx.Response(200, json={"texte": SECRET}), "reporting.warnings", {"id": 42, "x": SECRET})
    out = capsys.readouterr().out
    assert '"tache": "reporting.warnings"' in out and '"identifiant": "42"' in out
    assert SECRET not in out


def test_service_error_tronque():
    response = httpx.Response(503, json={"detail": "x" * 1000})
    assert len(service_error(response)) == 300


def test_attente_propre_a_la_tache():
    """reporting.report déclare wait_s (330 s) : une réponse en 0,2 s arrive directement malgré une attente globale
    de 0,05 s."""

    async def go():
        async def handler(_):
            await asyncio.sleep(0.2)
            return httpx.Response(200, json={"ok": True})

        settings = Settings(_env_file=None, jobs={"wait_timeout_realtime_s": 0.05})
        catalog = load_catalog(ROOT / "services.yaml", {})
        d = Dispatcher(settings, catalog, http=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
        job = await d.dispatch("reporting.report", {"id": 1})
        assert (job.status, job.result) == ("succeeded", {"ok": True})
        await d.close()

    asyncio.run(go())
