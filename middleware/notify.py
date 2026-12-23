"""Alert notifications: console locally, Huawei Cloud SMN (SMS / e-mail topic) in production.

SMN mode needs:  pip install huaweicloudsdksmn  and SMN_* + HUAWEICLOUD_SDK_AK/SK in .env.
Subscribe the on-call technician's phone and the team e-mail to the topic in the SMN console.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone

from middleware.settings import settings

log = logging.getLogger("aqualeak.notify")
SENT: list[dict] = []           # kept for tests and the dashboard "last notifications"


CLS_FR = {"burst": "casse", "growing_leak": "fuite qui s'aggrave", "background_leak": "fuite de fond",
          "unusual_consumption": "consommation inhabituelle", "operational_change": "manoeuvre vanne/pompe",
          "sensor_fault": "panne de capteur"}
PRIO_FR = {"critical": "CRITIQUE", "high": "HAUTE", "medium": "MOYENNE", "info": "INFO",
           "maintenance": "MAINTENANCE", "ignore": "IGNOREE"}


def format_alert(alert: dict, prefix: str = "", extra: str = "") -> tuple[str, str]:
    """French text: the SMS goes to Tunisian field teams. `prefix` marks the subject (RAPPEL, ESCALADE...),
    `extra` is added at the end of the message."""
    d = alert.get("details", {})
    cands = ", ".join(c["node"] for c in d.get("candidates", [])[:3]) or "n/d"
    subject = (f"[SABIL] {PRIO_FR.get(alert['priority'], alert['priority'].upper())} - "
               f"{CLS_FR.get(alert['cls'], alert['cls'])} secteur {alert['district']}")
    body = (f"{subject}\nConfiance {alert['confidence']:.0%}. Variation de debit {d.get('flow_change_pct', 0)} %, "
            f"de pression {d.get('pressure_change_m', 0)} m.\nTroncons les plus probables : noeuds {cands}.\n"
            f"Alerte n°{alert['id']} sur le tableau de bord." + (f"\n{extra}" if extra else ""))
    if prefix:
        subject, body = subject.replace("] ", f"] {prefix}", 1), body.replace("] ", f"] {prefix}", 1)
    return subject, body


def send(alert: dict, prefix: str = "", extra: str = "") -> None:
    subject, body = format_alert(alert, prefix, extra)
    SENT.append({"alert_id": alert["id"], "subject": subject, "priority": alert.get("priority"),
                 "channel": "smn" if settings.notify_mode == "smn" else "console",
                 "at": datetime.now(timezone.utc).replace(tzinfo=None).isoformat(timespec="seconds")})
    if settings.notify_mode != "smn":
        log.warning(body)
        return
    try:
        from huaweicloudsdkcore.auth.credentials import BasicCredentials
        from huaweicloudsdksmn.v2 import PublishMessageRequest, PublishMessageRequestBody, SmnClient
        from huaweicloudsdksmn.v2.region.smn_region import SmnRegion
        cred = BasicCredentials(settings.hw_ak, settings.hw_sk, settings.smn_project_id)
        client = SmnClient.new_builder().with_credentials(cred) \
            .with_region(SmnRegion.value_of(settings.smn_region)).build()
        req = PublishMessageRequest(topic_urn=settings.smn_topic_urn,
                                    body=PublishMessageRequestBody(subject=subject[:255], message=body))
        client.publish_message(req)
    except Exception as exc:  # never lose an alert because the notifier failed
        log.error("SMN publish failed (%s); alert logged instead:\n%s", exc, body)
