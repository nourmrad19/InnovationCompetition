"""Alert notifications: console locally, Huawei Cloud SMN (SMS / e-mail topic) in production.

SMN mode needs:  pip install huaweicloudsdksmn  and SMN_* + HUAWEICLOUD_SDK_AK/SK in .env.
Subscribe the on-call technician's phone and the team e-mail to the topic in the SMN console.
"""
from __future__ import annotations

import logging

from middleware.settings import settings

log = logging.getLogger("aqualeak.notify")
SENT: list[dict] = []           # kept for tests and the dashboard "last notifications"


def format_alert(alert: dict) -> tuple[str, str]:
    d = alert.get("details", {})
    cands = ", ".join(c["node"] for c in d.get("candidates", [])[:3]) or "n/a"
    subject = f"[AquaLeak] {alert['priority'].upper()} - {alert['cls'].replace('_', ' ')} in {alert['district']}"
    body = (f"{subject}\nConfidence {alert['confidence']:.0%}. Flow change {d.get('flow_change_pct', 0)} %, "
            f"pressure change {d.get('pressure_change_m', 0)} m.\nMost likely sections: {cands}.\n"
            f"Open alert #{alert['id']} on the dashboard.")
    return subject, body


def send(alert: dict) -> None:
    subject, body = format_alert(alert)
    SENT.append({"alert_id": alert["id"], "subject": subject})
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
