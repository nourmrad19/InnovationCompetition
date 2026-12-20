"""Load one LeakDB Hanoi scenario (real benchmark, 1 year, 30 min) in AquaLeak's format."""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from dataset.config import RAW_DIR

LEAKDB_DIR = RAW_DIR / "leakdb_hanoi"


def _read_info(path: Path) -> dict:
    df = pd.read_csv(path, skipinitialspace=True)
    return {str(k).strip(): str(v).strip() for k, v in zip(df.iloc[:, 0], df.iloc[:, 1])}


def load(scenario: int, nodes: list[str]) -> dict:
    """Return timestamps, P[T, len(nodes)], F[T] (m3/h), labels[T] and the leak list."""
    d = LEAKDB_DIR / f"Scenario-{scenario}"
    if not d.exists():
        raise FileNotFoundError(f"{d} missing - run: python -m dataset.fetch")
    cols = []
    for n in nodes:
        df = pd.read_csv(d / "Pressures" / f"Node_{n}.csv")
        cols.append(df["Value"].to_numpy(np.float32))
    ts = pd.to_datetime(df["Timestamp"])
    flow = pd.read_csv(d / "Flows" / "Link_1.csv")["Value"].to_numpy(np.float32)
    labels = pd.read_csv(d / "Labels.csv")["Label"].to_numpy(np.int8)
    leaks = []
    for f in sorted((d / "Leaks").glob("*_info.csv")) if (d / "Leaks").exists() else []:
        info = _read_info(f)
        leaks.append({"node": info["Leak Node"], "type": info["Leak Type"],
                      "start": pd.Timestamp(info["Leak Start"]), "end": pd.Timestamp(info["Leak End"]),
                      "diameter_m": float(info["Leak Diameter"])})
    return {"ts": ts, "P": np.stack(cols, 1), "F": np.abs(flow), "labels": labels, "leaks": leaks}


def available() -> list[int]:
    return sorted(int(p.name.split("-")[1]) for p in LEAKDB_DIR.glob("Scenario-*"))
