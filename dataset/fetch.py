"""Download the BattLeDIM benchmark (L-Town SCADA data 2018/2019 and the true leaks) into dataset/raw/battledim/.

    python -m dataset.fetch

Each file is checked against the checksum published by Zenodo. Source (open data):
  * BattLeDIM - https://zenodo.org/records/4017659 (L-Town: SCADA, true leaks, configuration), CC BY 4.0:
    Vrachimis et al., "BattLeDIM: Battle of the Leakage Detection and Isolation Methods", 2020

On Huawei Cloud: run this once in a ModelArts notebook and copy dataset/raw/ to OBS
(see docs/huawei-migration.md, "Dataset on OBS").
"""
from __future__ import annotations

import argparse
import hashlib
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from dataset.config import RAW_DIR

BATTLEDIM_URL = "https://zenodo.org/records/4017659/files/"
BATTLEDIM_MD5 = {                    # as published by Zenodo
    "2018_SCADA_Pressures.csv": "d389d8541350c19ff0bfc6b80f246d35", "2018_SCADA_Flows.csv": "d0602c06946b46287e956f007e4264ee",
    "2018_SCADA_Levels.csv": "92a512d6749ddf66fd6d99f2bdde6cc4", "2018_Leakages.csv": "c2c5fab90420da44f02e29775050abfe",
    "2019_SCADA_Pressures.csv": "5ea1e46d3f2f0a89a3f98d6fd39a851d", "2019_SCADA_Flows.csv": "28fc99fdcbf80fcd26079e7fe602d6dc",
    "2019_SCADA_Levels.csv": "e5a8050bd38729e4b7648b9d52abd5b1", "2019_Leakages.csv": "e1f0a43683813a90a9fec8562dde599b",
    "dataset_configuration.yaml": "48486401f5b4d0447023f5ce5d242c52",
}


def _download(name: str, out: Path) -> None:
    path = out / name
    md5 = lambda: hashlib.md5(path.read_bytes()).hexdigest()
    if path.exists() and md5() == BATTLEDIM_MD5[name]:
        return
    print("downloading", name)
    urllib.request.urlretrieve(f"{BATTLEDIM_URL}{name}?download=1", path)
    if md5() != BATTLEDIM_MD5[name]:
        path.unlink()
        raise RuntimeError(f"{name}: wrong checksum, run the command again")


def fetch_battledim() -> Path:
    out = RAW_DIR / "battledim"
    out.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(4) as ex:
        list(ex.map(lambda n: _download(n, out), BATTLEDIM_MD5))
    print("BattLeDIM files in", out)
    return out


def main() -> None:
    argparse.ArgumentParser(description=__doc__).parse_args()
    fetch_battledim()


if __name__ == "__main__":
    main()
