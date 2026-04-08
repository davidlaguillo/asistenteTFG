#!/usr/bin/env python3
"""
plot_rms.py

Plotea el RMS (VAD local) de tu CSV:
- Eje X: tiempo (s) desde la primera muestra
- Eje Y: RMS
- Colorea por fase: COLLECT / THINK / SPEAK

Uso:
  python3 plot_rms.py /ruta/a/rms_<call_id>.csv
  python3 plot_rms.py /ruta/a/rms_<call_id>.csv --out grafica.png
  python3 plot_rms.py /ruta/a/rms_<call_id>.csv --scatter
  python3 plot_rms.py /ruta/a/rms_<call_id>.csv --timecol ts_mono
"""

import argparse
import sys

import numpy as np
import pandas as pd
import matplotlib.pyplot as plt
from matplotlib.collections import LineCollection
from matplotlib.lines import Line2D


PHASE_COLORS = {
    "COLLECT": "#1f77b4",  # azul
    "THINK":   "#ff7f0e",  # naranja
    "SPEAK":   "#2ca02c",  # verde
}


def build_time_seconds(df: pd.DataFrame, timecol: str) -> np.ndarray:
    if timecol not in df.columns:
        raise ValueError(f"No existe la columna '{timecol}' en el CSV. Columnas: {list(df.columns)}")

    t = pd.to_numeric(df[timecol], errors="coerce").to_numpy()
    mask = np.isfinite(t)
    if not mask.any():
        raise ValueError(f"Columna '{timecol}' sin valores numéricos válidos.")

    t0 = t[mask][0]
    return (t - t0).astype(float)  # segundos (si es ts_epoch o ts_mono ya vienen en s)


def phase_to_color(ph: str) -> str:
    p = (ph or "").strip().upper()
    return PHASE_COLORS.get(p, "#7f7f7f")  # gris si fase desconocida


def plot_colored_line(x: np.ndarray, y: np.ndarray, phases: np.ndarray, title: str):
    # Segmentos (i-1 -> i) coloreados por la fase del punto i
    points = np.column_stack([x, y]).reshape(-1, 1, 2)
    segs = np.concatenate([points[:-1], points[1:]], axis=1)

    seg_colors = [phase_to_color(p) for p in phases[1:]]
    lc = LineCollection(segs, colors=seg_colors, linewidths=1.0)

    fig, ax = plt.subplots()
    ax.add_collection(lc)
    ax.set_xlim(np.nanmin(x), np.nanmax(x))
    ax.set_ylim(np.nanmin(y) * 0.95 if np.nanmin(y) > 0 else np.nanmin(y), np.nanmax(y) * 1.05)

    ax.set_title(title)
    ax.set_xlabel("Tiempo (s)")
    ax.set_ylabel("RMS")
    ax.grid(True, alpha=0.3)

    # Leyenda
    handles = [
        Line2D([0], [0], color=PHASE_COLORS["COLLECT"], lw=2, label="COLLECT"),
        Line2D([0], [0], color=PHASE_COLORS["THINK"],   lw=2, label="THINK"),
        Line2D([0], [0], color=PHASE_COLORS["SPEAK"],   lw=2, label="SPEAK"),
    ]
    ax.legend(handles=handles, loc="upper right")

    return fig, ax


def plot_scatter(x: np.ndarray, y: np.ndarray, phases: np.ndarray, title: str):
    colors = [phase_to_color(p) for p in phases]

    fig, ax = plt.subplots()
    ax.scatter(x, y, c=colors, s=6, linewidths=0)
    ax.set_title(title)
    ax.set_xlabel("Tiempo (s)")
    ax.set_ylabel("RMS")
    ax.grid(True, alpha=0.3)

    handles = [
        Line2D([0], [0], marker="o", color="w", markerfacecolor=PHASE_COLORS["COLLECT"], markersize=7, label="COLLECT"),
        Line2D([0], [0], marker="o", color="w", markerfacecolor=PHASE_COLORS["THINK"],   markersize=7, label="THINK"),
        Line2D([0], [0], marker="o", color="w", markerfacecolor=PHASE_COLORS["SPEAK"],   markersize=7, label="SPEAK"),
    ]
    ax.legend(handles=handles, loc="upper right")
    return fig, ax


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("csv", help="CSV generado por tu dump (rms_<call_id>.csv)")
    ap.add_argument("--out", default=None, help="Ruta de salida (png). Si no se indica, muestra ventana.")
    ap.add_argument("--scatter", action="store_true", help="Usa scatter (puntos). Por defecto usa línea segmentada.")
    ap.add_argument("--timecol", default="ts_mono", choices=["ts_mono", "ts_epoch"],
                    help="Columna de tiempo a usar para el eje X (en segundos).")
    ap.add_argument("--maxpoints", type=int, default=0,
                    help="Si >0, limita a ese número de puntos (submuestreo uniforme) para CSVs enormes.")
    args = ap.parse_args()

    df = pd.read_csv(args.csv)

    required = {"rms", "phase"}
    missing = required - set(df.columns)
    if missing:
        raise SystemExit(f"Faltan columnas en el CSV: {missing}. Columnas: {list(df.columns)}")

    # Submuestreo opcional
    if args.maxpoints and len(df) > args.maxpoints:
        idx = np.linspace(0, len(df) - 1, args.maxpoints).astype(int)
        df = df.iloc[idx].reset_index(drop=True)

    x = build_time_seconds(df, args.timecol)
    y = pd.to_numeric(df["rms"], errors="coerce").to_numpy(dtype=float)
    phases = df["phase"].astype(str).to_numpy()

    # Limpieza NaNs
    ok = np.isfinite(x) & np.isfinite(y)
    x, y, phases = x[ok], y[ok], phases[ok]

    if len(x) < 2:
        raise SystemExit("No hay suficientes puntos válidos para plotear.")

    title = f"RMS vs tiempo ({args.timecol}) - {args.csv.split('/')[-1]}"

    if args.scatter:
        fig, _ = plot_scatter(x, y, phases, title)
    else:
        fig, _ = plot_colored_line(x, y, phases, title)

    fig.tight_layout()

    if args.out:
        fig.savefig(args.out, dpi=150)
        print(f"Guardado: {args.out}")
    else:
        plt.show()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
