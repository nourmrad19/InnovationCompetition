"""Create the AquaLeak product, devices and data-forwarding rule in Huawei Cloud IoTDA.

    pip install huaweicloudsdkiotda
    python infra/huawei/iotda_setup.py --district D1 --api-url http://<ecs-ip>:8000            # dry run
    python infra/huawei/iotda_setup.py --district D1 --api-url http://<ecs-ip>:8000 --apply    # create

Env: HUAWEICLOUD_SDK_AK, HUAWEICLOUD_SDK_SK, IOTDA_ENDPOINT (IoTDA console > Overview >
Access Details > application HTTPS endpoint), IOTDA_PROJECT_ID.
IoTDA standard edition has a free unit tier; check the console before creating paid units.
Device secrets are written to infra/huawei/iotda_devices.json (git-ignored), never printed.
"""
from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--district", default="D1")
    ap.add_argument("--api-url", required=True, help="public URL of the AquaLeak API")
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()

    from ai.ltown import ARTIFACTS
    from middleware.iot import METERS
    meta = json.loads((ARTIFACTS / "pipeline.json").read_text())
    devices = [f"AQ-{n}" for n in [*meta["sensors"], *METERS]]
    model = json.loads((Path(__file__).parent / "iotda_product_model.json").read_text())
    forward_url = args.api_url.rstrip("/") + "/iot/iotda"
    print(f"Product: {model['name']} | devices: {', '.join(devices)} | forwarding to {forward_url}")
    if not args.apply:
        print("Dry run. Add --apply to create the resources.")
        return

    from huaweicloudsdkcore.auth.credentials import BasicCredentials, DerivedCredentials
    from huaweicloudsdkiotda.v5 import (AddDevice, AddDeviceRequest, AddProduct, AuthInfo, ChannelDetail,
                                        CreateProductRequest, CreateRoutingRuleRequest, CreateRuleActionRequest,
                                        HttpForwarding, IoTDAClient, AddRuleReq, AddActionReq, RoutingRuleSubject,
                                        ServiceCapability, ServiceProperty)

    cred = BasicCredentials(os.environ["HUAWEICLOUD_SDK_AK"], os.environ["HUAWEICLOUD_SDK_SK"],
                            os.environ.get("IOTDA_PROJECT_ID")) \
        .with_derived_predicate(DerivedCredentials.get_default_derived_predicate())
    client = IoTDAClient.new_builder().with_credentials(cred).with_endpoints([os.environ["IOTDA_ENDPOINT"]]).build()

    caps = [ServiceCapability(service_id=s["service_id"], service_type=s["service_type"], description=s["description"],
                              properties=[ServiceProperty(**p) for p in s["properties"]])
            for s in model["service_capabilities"]]
    product = client.create_product(CreateProductRequest(body=AddProduct(
        name=f"{model['name']}_{args.district}", device_type=model["device_type"],
        protocol_type=model["protocol_type"], data_format=model["data_format"],
        manufacturer_name=model["manufacturer_name"], industry=model["industry"],
        description=model["description"], service_capabilities=caps)))
    print("product", product.product_id)

    out = {}
    for node_id in devices:
        secret = secrets.token_hex(16)
        d = client.add_device(AddDeviceRequest(body=AddDevice(
            node_id=node_id, device_name=f"aqualeak_{node_id}", product_id=product.product_id,
            auth_info=AuthInfo(auth_type="SECRET", secret=secret))))
        out[node_id] = {"device_id": d.device_id, "secret": secret}
        print("device", node_id, d.device_id)

    rule = client.create_routing_rule(CreateRoutingRuleRequest(body=AddRuleReq(
        rule_name=f"aqualeak_{args.district}_to_api", subject=RoutingRuleSubject(resource="device.property", event="report"),
        app_type="GLOBAL", description="Forward station reports to the AquaLeak API")))
    client.create_rule_action(CreateRuleActionRequest(body=AddActionReq(
        rule_id=rule.rule_id, channel="HTTP_FORWARDING",
        channel_detail=ChannelDetail(http_forwarding=HttpForwarding(url=forward_url)))))
    print("forwarding rule", rule.rule_id, "-> activate it in the IoTDA console (Rules > Data Forwarding).")
    (Path(__file__).parent / "iotda_devices.json").write_text(json.dumps(out, indent=2))
    print("device secrets saved to infra/huawei/iotda_devices.json (git-ignored)")


if __name__ == "__main__":
    main()
