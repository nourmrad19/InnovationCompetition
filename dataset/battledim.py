"""Load the BattLeDIM (L-Town) SCADA years in AquaLeak's format: 30-min means of the 5-min data.

Important: customer demand in 2019 is an exact copy of 2018. Never use one year as the
"expected value" of the other: it would reveal the leaks and cannot work in a real city.
"""
from __future__ import annotations

from dataclasses import dataclass

import networkx as nx
import numpy as np
import pandas as pd

from dataset.config import LTOWN_INLETS, LTOWN_INP, LTOWN_PRESSURE, LTOWN_PUMP, LTOWN_RAW, LTOWN_TANK


@dataclass
class Year:
    ts: pd.DatetimeIndex
    P: np.ndarray           # [T, 33] pressures (m)
    F: np.ndarray           # [T, 3] total inlet flow, pump flow (m3/h), tank level (m)
    leaks: pd.DataFrame     # [T, leaks] true leak flow (m3/h); evaluation only, never a model input


def _csv(name: str) -> pd.DataFrame:
    path = LTOWN_RAW / name
    if not path.exists():
        raise FileNotFoundError(f"{path} missing - run: python -m dataset.fetch")
    df = pd.read_csv(path, sep=";", decimal=",", index_col=0, parse_dates=True)
    step = df.index.to_series().diff().dropna()
    if df.isna().any().any() or df.index.has_duplicates or (step != pd.Timedelta("5min")).any():
        raise ValueError(f"{name}: missing values, duplicates or gaps - download it again")
    return df.resample("30min").mean()


def load(year: int) -> Year:
    p = _csv(f"{year}_SCADA_Pressures.csv")[LTOWN_PRESSURE]
    f = _csv(f"{year}_SCADA_Flows.csv")
    lev = _csv(f"{year}_SCADA_Levels.csv")
    F = np.stack([f[LTOWN_INLETS].sum(axis=1), f[LTOWN_PUMP], lev[LTOWN_TANK]], 1)
    return Year(p.index, p.to_numpy(np.float64), F.astype(np.float64), _csv(f"{year}_Leakages.csv"))


def graph() -> nx.Graph:
    """Network graph with pipe lengths (valves and pumps count as 1 m)."""
    import wntr
    wn = wntr.network.WaterNetworkModel(str(LTOWN_INP))
    G = nx.Graph()
    for name, l in wn.links():
        G.add_edge(l.start_node_name, l.end_node_name, id=name,
                   length=float(l.length) if l.link_type == "Pipe" else 1.0)
    return G


def distance_to_pipe(G: nx.Graph, pipe: str) -> dict[str, float]:
    """Distance along the pipes from every node to the middle of `pipe`."""
    a, b, d = next((a, b, d) for a, b, d in G.edges(data=True) if d["id"] == pipe)
    da = nx.single_source_dijkstra_path_length(G, a, weight="length")
    db = nx.single_source_dijkstra_path_length(G, b, weight="length")
    return {n: min(da[n], db[n]) + d["length"] / 2 for n in G}
