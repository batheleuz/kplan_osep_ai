from pathlib import Path

import pytest
from app.catalog import (
    BackendReason,
    CatalogError,
    Latency,
    ReplyFormat,
    Transport,
    backend_reason,
    load_catalog,
)
from app.config import ExternalLLMSettings
from app.sovereignty import SovereigntyError

ROOT = Path(__file__).parent.parent


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "services.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def test_annuaire_du_depot():
    catalog = load_catalog(ROOT / "services.yaml", {"REPORTING__API_KEY": "r" * 16})
    assert set(catalog.tasks) == {
        "indexation", "chat", "reporting.warnings", "reporting.report", "reporting.alerts_summary",
    }
    assert catalog.tasks["indexation"].transport is Transport.RABBITMQ
    chat = catalog.tasks["chat"]
    assert (chat.format, chat.external, chat.requires_user) == (ReplyFormat.TASK_REPLY, True, True)
    report = catalog.tasks["reporting.report"]
    assert (report.format, report.latency, report.requires_user) == (ReplyFormat.HTTP, Latency.REALTIME, False)
    assert catalog.service(report).endpoint(report.path) == "http://localhost:8003/v1/reports"
    assert catalog.services["reporting"].api_key.get_secret_value() == "r" * 16
    assert catalog.services["rag"].api_key is None  # variable absente : pas de jeton
    assert (report.wait_s, catalog.tasks["reporting.warnings"].wait_s) == (330, None)


def test_variables(tmp_path):
    path = write(tmp_path, """
services:
  s:
    url: "${S_URL:-http://localhost:9000}"
tasks:
  s.op:
    transport: http
    service: s
    path: /v1/op
    latency: temps_reel
""")
    assert load_catalog(path, {}).services["s"].url == "http://localhost:9000"
    assert load_catalog(path, {"S_URL": "http://10.0.0.5:9000"}).services["s"].url == "http://10.0.0.5:9000"


RMQ = "transport: rabbitmq, latency: asynchrone"


@pytest.mark.parametrize(("text", "message"), [
    ("tasks: {x: {transport: http, latency: temps_reel}}", "service"),
    (f"tasks: {{x: {{{RMQ}, path: /a}}}}", "RabbitMQ"),
    ("tasks: {x: {transport: http, service: absent, path: /a, latency: temps_reel}}", "non déclaré"),
    (f"tasks: {{X-Y: {{{RMQ}}}}}", "nom invalide"),
    (f"tasks: {{x: {{{RMQ}, external: true}}}}", "external"),
    (f"tasks: {{x: {{{RMQ}, inconnu: 1}}}}", "inconnu"),
    ("services: {s: {url: 'http://localhost:1'}}\n"
     "tasks: {x: {transport: http, service: s, path: /a, latency: temps_reel, timeout_s: 10, wait_s: 20}}", "wait_s"),
    (f'services: {{s: {{url: "${{ABSENTE}}"}}}}\ntasks: {{x: {{{RMQ}}}}}', "ABSENTE"),
    ("services: {s: {url: 'http://localhost:1'}}", "aucune tâche"),
    ("autre: 1", "sections inconnues"),
    ("- une liste", "sections"),
    ("tasks: [x]", "associer des noms"),
    ("tasks: {x: rabbitmq}", "entrée invalide"),
    ("tasks: {x: [", "illisible"),
])
def test_annuaire_invalide(tmp_path, text, message):
    with pytest.raises(CatalogError, match=message):
        load_catalog(write(tmp_path, text), {})


def test_chemin_et_jeton_invalides(tmp_path):
    base = "services: {s: {url: 'http://localhost:1', api_key_env: K}}\n"
    task = "tasks: {{x: {{transport: http, service: s, latency: temps_reel, path: '{}'}}}}"
    with pytest.raises(CatalogError, match="path"):
        load_catalog(write(tmp_path, base + task.format("/a/../b")), {})
    with pytest.raises(CatalogError, match="jeton trop court"):
        load_catalog(write(tmp_path, base + task.format("/a")), {"K": "court"})


def test_adresse_publique_refusee(tmp_path):
    text = f"services: {{s: {{url: 'http://8.8.8.8'}}}}\ntasks: {{x: {{{RMQ}}}}}"
    with pytest.raises(SovereigntyError):
        load_catalog(write(tmp_path, text), {})


def test_decision_externe():
    catalog = load_catalog(ROOT / "services.yaml", {})
    ouvert = ExternalLLMSettings(enabled=True, allow_document_context=True)
    assert backend_reason(catalog.tasks["chat"], ouvert, external_authorized=True) is BackendReason.EXTERNE_AUTORISE
    assert backend_reason(catalog.tasks["chat"], ouvert, external_authorized=False) is (
        BackendReason.AUTORISATION_ABSENTE
    )
    assert backend_reason(catalog.tasks["reporting.report"], ouvert, external_authorized=True) is (
        BackendReason.TACHE_SANS_EXTERNE
    )
    assert backend_reason(catalog.tasks["indexation"], ouvert, external_authorized=True) is (
        BackendReason.TACHE_ASYNCHRONE
    )
    ferme = ExternalLLMSettings()
    assert backend_reason(catalog.tasks["chat"], ferme, external_authorized=True) is BackendReason.EXTERNE_DESACTIVE
