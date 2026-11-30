"""Cada cuánto se renuevan las webcams de Baqueira (web/webcams.html).

Lo pidió Javier el 2026-11-30: medir durante varios días el patrón con que
la estación sube sus fotos fijas y Roundshot sus panorámicas, para saber lo
recientes que son las imágenes que enseña COTA.

Corre en GitHub Actions (.github/workflows/mide.yml) para no depender de
un ordenador encendido: cada trabajo mide unas 5 h 45 min, guarda los datos
con un commit y lanza el siguiente.

Qué se mira, cada 2 minutos (sólo lo público, lo mismo que pide un navegador):
  - Fotos fijas (S3 de la estación): `Last-Modified` (cuándo se subió) y
    `ETag` (si la imagen cambió de verdad). Cuando cambia el ETag se piden
    los primeros 64 KB para leer la hora de la toma del EXIF
    (DateTimeOriginal, que la cámara pone en hora de Madrid: el 2026-11-30
    una foto subida a las 12:00 UTC decía 12:29:57, media hora antes).
  - Panorámicas (Roundshot): adónde redirige `backend.roundshot.com/cams/<id>`;
    la dirección lleva la hora de la toma.

Se apunta sólo lo que cambia (`datos/eventos.csv`) y un latido por vuelta
(`datos/latidos.csv`), para saber cuándo no se midió (entre un trabajo y el
siguiente, sin red). Los primeros datos se tomaron en un Mac
(`datos/*_mac.csv`); el análisis lee todos y quita repetidos.

    python3 ritmo.py sondea --minutos 345 --hasta 2026-12-07T12:07:00Z
    python3 ritmo.py analiza [--guarda]     # escribe datos/resumen.json
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import ssl
import statistics
import sys
import time
import urllib.error
import urllib.request
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from zoneinfo import ZoneInfo

try:
    import certifi
except ImportError:      # en GitHub Actions, los certificados del sistema
    certifi = None

RAIZ = Path(__file__).resolve().parent
DIR = RAIZ / "datos"
EVENTOS = DIR / "eventos.csv"
LATIDOS = DIR / "latidos.csv"
RESUMEN = DIR / "resumen.json"
MADRID = ZoneInfo("Europe/Madrid")
CADA_S = 120

S3 = "https://baqueira-static.s3.eu-south-2.amazonaws.com/webcams/miniaturas/"
RS = "https://backend.roundshot.com/cams/"
# La misma lista que web/mundo/webcams.js (nombre, clave).
FIJAS = {
    "Orri": "2-Beret-orri_pos18",
    "Superior TSD Blanhiblar": "3-Beret-beret_blanhiblar_2245_pos2",
    "Dossau y Clòt der Os": "4-Beret-beret_blanhiblar_2245_pos18",
    "Snowpark Era Marmòta": "5-Beret-beret_snowpark_pos4",
    "Superior Saumet": "1-Baciver-saumet_2380_pos1",
    "Saumet 2": "2-Baciver-saumet_2380_pos2",
    "Superior TSD Mirador": "1-Baqueira-baqueira_2300_pos1",
    "Baqueira 1500": "2-Baqueira-baqueira_1500_pos3",
    "Superior TSD Jorge Jordana": "3-Baqueira-baqueira2500_pos7",
    "Baqueira 1800": "5-Baqueira-orri_casteras_pos15",
    "Bonaigua 2070": "1-Bonaigua-bonaigua_2000_pos1",
    "Superior TSD Teso dera Mina": "2-Bonaigua-teso_2500_pos3",
    "TS Cap del Port": "3-Bonaigua-bonaigua_2000_pos5",
    "Bonaigua 2000": "4-Bonaigua-bonaigua_2000_pos9",
}
PANORAMICAS = {
    "Blanhiblar": "0f71ec4e12c4b7f799dbdb4a84156818",
    "El Bosque": "0f395c647a170e7e11461120641b0719",
    "Teso dera Mina": "75c0371d5b6f20c1b2e7fe208f6f1f67",
    "Bonaigua": "c269fcba03aaa7510a3cef70902a2a84",
}
CAMPOS = ["sondeo_utc", "camara", "tipo", "subida_utc", "etag", "toma_local"]
UA = {"User-Agent": "Mozilla/5.0 (COTA medicion)"}
# El Python de Homebrew no trae los certificados: certifi si está.
CTX = ssl.create_default_context(cafile=certifi.where() if certifi else None)


class SinRedireccion(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


_sin_redir = urllib.request.build_opener(SinRedireccion, urllib.request.HTTPSHandler(context=CTX))


def ahora_utc() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def cabecera_fija(clave: str) -> tuple[str, str]:
    req = urllib.request.Request(f"{S3}{clave}-large.jpg", method="HEAD", headers=UA)
    with urllib.request.urlopen(req, timeout=20, context=CTX) as r:
        lm = parsedate_to_datetime(r.headers["Last-Modified"]).astimezone(timezone.utc)
        return lm.isoformat(), r.headers.get("ETag", "").strip('"')


def toma_exif(clave: str) -> str:
    """DateTimeOriginal del EXIF, tal cual (hora local de la cámara)."""
    req = urllib.request.Request(f"{S3}{clave}-large.jpg", headers={**UA, "Range": "bytes=0-65535"})
    with urllib.request.urlopen(req, timeout=30, context=CTX) as r:
        d = r.read()
    m = re.search(rb"(20\d\d):(\d\d):(\d\d) (\d\d):(\d\d):(\d\d)", d)
    return "" if not m else "{}-{}-{}T{}:{}:{}".format(*(x.decode() for x in m.groups()))


def toma_roundshot(cam: str) -> str:
    """Hora de Madrid de la última toma, leída de la redirección."""
    req = urllib.request.Request(f"{RS}{cam}", method="HEAD", headers=UA)
    try:
        _sin_redir.open(req, timeout=20)
        return ""
    except urllib.error.HTTPError as e:
        loc = e.headers.get("Location", "") if e.code in (301, 302, 303, 307) else ""
    m = re.search(r"(\d{4})-(\d\d)-(\d\d)-(\d\d)-(\d\d)-(\d\d)_full\.jpg", loc)
    return "" if not m else "{}-{}-{}T{}:{}:{}".format(*m.groups())


def anota(fila: dict) -> None:
    nuevo = not EVENTOS.exists()
    with EVENTOS.open("a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=CAMPOS)
        if nuevo:
            w.writeheader()
        w.writerow(fila)


def ultimo_visto() -> dict[str, str]:
    """Lo último apuntado de cada cámara (para no repetir tras reiniciar)."""
    visto: dict[str, str] = {}
    if EVENTOS.exists():
        with EVENTOS.open(encoding="utf-8") as f:
            for r in csv.DictReader(f):
                visto[r["camara"]] = r["etag"] if r["tipo"] == "fija" else r["toma_local"]
    return visto


def sondea(minutos: float, hasta: datetime) -> None:
    DIR.mkdir(parents=True, exist_ok=True)
    fin = min(time.time() + minutos * 60, hasta.timestamp())
    visto = ultimo_visto()
    print(f"Midiendo hasta {datetime.fromtimestamp(fin, MADRID):%Y-%m-%d %H:%M} (Madrid)", flush=True)
    while time.time() < fin:
        t0 = time.time()
        s = ahora_utc().isoformat()
        errores = 0
        for nombre, clave in FIJAS.items():
            try:
                subida, etag = cabecera_fija(clave)
                if etag and visto.get(nombre) != etag:
                    anota({"sondeo_utc": s, "camara": nombre, "tipo": "fija", "subida_utc": subida,
                           "etag": etag, "toma_local": toma_exif(clave)})
                    visto[nombre] = etag
            except Exception as e:  # red caída, 5xx: cuenta como hueco de esa cámara
                errores += 1
                print(f"{s} {nombre}: {e}", file=sys.stderr, flush=True)
        for nombre, cam in PANORAMICAS.items():
            try:
                toma = toma_roundshot(cam)
                if toma and visto.get(nombre) != toma:
                    anota({"sondeo_utc": s, "camara": nombre, "tipo": "panoramica", "subida_utc": "",
                           "etag": "", "toma_local": toma})
                    visto[nombre] = toma
            except Exception as e:
                errores += 1
                print(f"{s} {nombre}: {e}", file=sys.stderr, flush=True)
        with LATIDOS.open("a", encoding="utf-8") as f:
            f.write(f"{s},{errores}\n")
        time.sleep(max(5, CADA_S - (time.time() - t0)))


# ------------------------------------------------------------------ análisis

def _min(td: timedelta) -> float:
    return round(td.total_seconds() / 60, 1)


def _reparto(valores: list[float]) -> dict:
    if not valores:
        return {}
    v = sorted(valores)
    q = lambda p: v[min(len(v) - 1, int(p * len(v)))]
    return {"n": len(v), "min": v[0], "p10": q(.1), "mediana": statistics.median(v), "p90": q(.9), "max": v[-1]}


def _eventos() -> list[dict]:
    """Todos los eventos (los del Mac y los de GitHub), sin repetidos: el
    mismo cambio visto dos veces se queda con el primer sondeo."""
    filas = []
    for p in sorted(DIR.glob("eventos*.csv")):
        with p.open(encoding="utf-8") as f:
            filas += list(csv.DictReader(f))
    filas.sort(key=lambda r: r["sondeo_utc"])
    vistos, unicas = set(), []
    for r in filas:
        k = (r["camara"], r["etag"] if r["tipo"] == "fija" else r["toma_local"])
        if k not in vistos:
            vistos.add(k)
            unicas.append(r)
    return unicas


def analiza() -> dict:
    latidos = set()
    for p in DIR.glob("latidos*.csv"):
        with p.open(encoding="utf-8") as f:
            for linea in f:
                if linea.strip():
                    t, err = linea.strip().split(",")
                    latidos.add((datetime.fromisoformat(t), int(err)))
    latidos = sorted(latidos)
    huecos = [(a[0], b[0]) for a, b in zip(latidos, latidos[1:]) if b[0] - a[0] > timedelta(seconds=CADA_S * 2.5)]
    ev = _eventos()

    def tras_hueco(t: datetime) -> bool:
        """El cambio se vio en el primer sondeo después de un hueco: su
        intervalo no vale (pudo haber subidas que no se vieron)."""
        return any(a < t <= b + timedelta(seconds=CADA_S * 1.5) for a, b in huecos)

    res: dict = {
        "medido_desde_utc": latidos[0][0].isoformat(), "medido_hasta_utc": latidos[-1][0].isoformat(),
        "sondeos": len(latidos), "cada_s": CADA_S,
        "huecos": [{"desde_utc": a.isoformat(), "hasta_utc": b.isoformat(), "min": _min(b - a)} for a, b in huecos],
    }

    # Fotos fijas: intervalo entre subidas, retraso toma → subida, por hora.
    fijas = defaultdict(list)
    for r in ev:
        if r["tipo"] == "fija":
            fijas[r["camara"]].append(r)
    por_camara, intervalos_todos, retrasos_todos = {}, [], []
    subidas_por_hora, tomas_por_hora = Counter(), Counter()
    lotes = Counter()
    for cam, filas in fijas.items():
        subidas = [datetime.fromisoformat(r["subida_utc"]) for r in filas]
        inter = [_min(b - a) for a, b, r in zip(subidas, subidas[1:], filas[1:])
                 if not tras_hueco(datetime.fromisoformat(r["sondeo_utc"]))]
        retr = []
        for r, sub in zip(filas, subidas):
            subidas_por_hora[sub.astimezone(MADRID).hour] += 1
            lotes[sub.replace(second=0)] += 1
            if r["toma_local"]:
                toma = datetime.fromisoformat(r["toma_local"]).replace(tzinfo=MADRID)
                tomas_por_hora[toma.hour] += 1
                retr.append(_min(sub - toma))
        intervalos_todos += inter
        retrasos_todos += retr
        por_camara[cam] = {"cambios": len(filas), "intervalo_min": _reparto(inter), "retraso_toma_subida_min": _reparto(retr)}
    res["fijas"] = {
        "intervalo_min": _reparto(intervalos_todos),
        "retraso_toma_subida_min": _reparto(retrasos_todos),
        "subidas_por_hora_madrid": dict(sorted(subidas_por_hora.items())),
        "tomas_por_hora_madrid": dict(sorted(tomas_por_hora.items())),
        # ¿Suben todas a la vez? Cuántas cámaras cambian en el mismo minuto.
        "camaras_por_lote": dict(sorted(Counter(lotes.values()).items())),
        "por_camara": por_camara,
    }

    # Panorámicas: intervalo entre tomas y retraso hasta que se ven.
    panos = defaultdict(list)
    for r in ev:
        if r["tipo"] == "panoramica":
            panos[r["camara"]].append(r)
    pres = {}
    for cam, filas in panos.items():
        tomas = [datetime.fromisoformat(r["toma_local"]).replace(tzinfo=MADRID) for r in filas]
        inter = [_min(b - a) for a, b, r in zip(tomas, tomas[1:], filas[1:])
                 if not tras_hueco(datetime.fromisoformat(r["sondeo_utc"]))]
        visto = [_min(datetime.fromisoformat(r["sondeo_utc"]) - t) for r, t in zip(filas, tomas)
                 if not tras_hueco(datetime.fromisoformat(r["sondeo_utc"]))]
        pres[cam] = {"tomas": len(filas), "intervalo_min": _reparto(inter),
                     "toma_a_visto_min": _reparto(visto),
                     "tomas_por_hora_madrid": dict(sorted(Counter(t.hour for t in tomas).items()))}
    res["panoramicas"] = pres
    return res


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = p.add_subparsers(dest="orden", required=True)
    s = sub.add_parser("sondea")
    s.add_argument("--minutos", type=float, default=345)
    s.add_argument("--hasta", type=datetime.fromisoformat, required=True, help="fin de la medición, ISO con zona")
    a = sub.add_parser("analiza")
    a.add_argument("--guarda", action="store_true", help="escribe datos/resumen.json")
    args = p.parse_args()
    if args.orden == "sondea":
        sondea(args.minutos, args.hasta)
    else:
        res = analiza()
        print(json.dumps(res, ensure_ascii=False, indent=1))
        if args.guarda:
            RESUMEN.write_text(json.dumps(res, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
