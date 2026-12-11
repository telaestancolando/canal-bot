"""Montaje final de los vídeos 3D: une los segmentos renderizados y dibuja encima, fotograma a
fotograma, la marca, las tarjetas de título, los subtítulos tipo karaoke, las etiquetas que
siguen a cada pieza, la lluvia y los relámpagos, las tarjetas de comparación y el audio."""
import glob
import json
import math
import os
import random
import re
import subprocess
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

RAIZ = Path(__file__).resolve().parent


def fuente(peso, tam):
    for p in (RAIZ / "assets" / f"Inter-{peso}.otf", RAIZ / f"Inter-{peso}.otf",
              Path(f"/usr/share/fonts/opentype/inter/Inter-{peso}.otf"),
              Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")):
        if p.exists():
            return ImageFont.truetype(str(p), int(tam))
    return ImageFont.load_default()


def hexrgb(h, a=255):
    h = h.lstrip("#")
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), a)


def ease(t):
    t = min(max(t, 0.0), 1.0)
    return 1 - (1 - t) ** 3


# ---------------------------------------------------------------- capas fijas

def capa_marca(W, H, canal, acento):
    im = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    v = H > W
    s = W / (1080 if v else 1920)
    x, y = int(46 * s), int((150 if v else 44) * s)
    f = fuente("Black", 22 * s)
    txt = " ".join(canal.upper())
    d.text((x + 1, y + 1), txt, font=f, fill=(0, 0, 0, 120))
    d.text((x, y), txt, font=f, fill=(255, 255, 255, 235))
    d.rectangle([x, y + int(30 * s), x + int(36 * s), y + int(34 * s)], fill=hexrgb(acento))
    return im


def capa_vineta(W, H, fuerza=0.35):
    yy, xx = np.mgrid[0:H, 0:W]
    r = np.sqrt(((xx - W / 2) / (W / 2)) ** 2 + ((yy - H / 2) / (H / 2)) ** 2)
    a = np.clip((r - 0.75) / 0.7, 0, 1) ** 1.6 * 255 * fuerza
    arr = np.zeros((H, W, 4), np.uint8)
    arr[..., 3] = a.astype(np.uint8)
    return Image.fromarray(arr, "RGBA")


def tarjeta(W, H, etiqueta, titulo, acento, numero=None, oscura=False):
    """Tarjeta crema con etiqueta pequeña y título grande (estilo 'ALA / 02 · Sustentación')."""
    v = H > W
    s = W / (1080 if v else 1920)
    f_e = fuente("Bold", 17 * s)
    f_t = fuente("Black", (58 if v else 52) * s)
    texto = titulo if numero is None else numero
    tmp = ImageDraw.Draw(Image.new("RGBA", (10, 10)))
    tw = tmp.textlength(texto, font=f_t)
    while tw > W * 0.84 and f_t.size > 20:  # títulos largos: letra más pequeña para que quepan
        f_t = fuente("Black", f_t.size * 0.92)
        tw = tmp.textlength(texto, font=f_t)
    ew = tmp.textlength(etiqueta.upper(), font=f_e) + 24 * s
    w = int(max(tw, ew) + 44 * s)
    h = int((112 if v else 104) * s)
    im = Image.new("RGBA", (w + 12, h + 14), (0, 0, 0, 0))
    sh = Image.new("RGBA", im.size, (0, 0, 0, 0))
    ImageDraw.Draw(sh).rounded_rectangle([6, 8, w + 6, h + 8], radius=int(8 * s), fill=(0, 0, 0, 90))
    im = Image.alpha_composite(im, sh.filter(ImageFilter.GaussianBlur(5)))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle([0, 0, w, h], radius=int(8 * s), fill=hexrgb("#10151E", 225) if oscura else hexrgb("#F3EFE4"))
    if oscura:
        d.rectangle([0, 0, int(6 * s), h], fill=hexrgb(acento))
    if etiqueta:
        d.rectangle([int(20 * s), int(20 * s), int(32 * s), int(24 * s)], fill=hexrgb(acento))
        d.text((int(40 * s), int(13 * s)), etiqueta.upper(), font=f_e, fill=hexrgb("#AEB6C2") if oscura else hexrgb("#2A2A2A"))
    d.text((int(20 * s), int(36 * s)), texto, font=f_t, fill=(255, 255, 255, 255) if oscura else hexrgb("#111418"))
    return im


def etiqueta_png(texto, s, color_fondo="#FFFFFF", color_texto="#111418"):
    f = fuente("Bold", 26 * s)
    tmp = ImageDraw.Draw(Image.new("RGBA", (10, 10)))
    w = int(tmp.textlength(texto, font=f) + 26 * s)
    h = int(44 * s)
    im = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle([0, 0, w - 1, h - 1], radius=int(6 * s), fill=hexrgb(color_fondo), outline=(20, 20, 20, 255), width=max(1, int(2 * s)))
    d.text((w / 2, h / 2), texto, font=f, fill=hexrgb(color_texto), anchor="mm")
    return im


def perfil_naca(n=60, t=0.12, m=0.02, p=0.4):
    b = np.linspace(0, math.pi, n)
    x = (1 - np.cos(b)) / 2
    yt = 5 * t * (0.2969 * np.sqrt(x) - 0.126 * x - 0.3516 * x ** 2 + 0.2843 * x ** 3 - 0.1036 * x ** 4)
    yc = np.where(x < p, m / p ** 2 * (2 * p * x - x ** 2), m / (1 - p) ** 2 * ((1 - 2 * p) + 2 * p * x - x ** 2))
    return np.concatenate([np.stack([x, yc + yt], 1)[::-1], np.stack([x, yc - yt], 1)[1:]])


def tarjeta_comparacion(W, H, filas, acento):
    """Panel oscuro con 2 filas: título + perfil de ala con su ángulo (sin preguntas al público)."""
    v = H > W
    s = W / (1080 if v else 1920)
    w = int(W * (0.88 if v else 0.6))
    hf = int(190 * s)
    im = Image.new("RGBA", (w, hf * len(filas) + int(20 * s) * (len(filas) - 1)), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    letras = "ABCD"
    for i, fila in enumerate(filas[:3]):
        y0 = i * (hf + int(20 * s))
        d.rectangle([0, y0, w - 1, y0 + hf], fill=(14, 18, 24, 215), outline=(235, 238, 242, 200), width=max(1, int(2 * s)))
        d.text((int(28 * s), y0 + hf / 2), letras[i], font=fuente("Black", 110 * s), fill=(240, 240, 240, 255), anchor="lm")
        tit = fila.get("titulo", "")
        d.text((int(150 * s), y0 + int(26 * s)), tit, font=fuente("Black", 34 * s), fill=(245, 245, 245, 255))
        if fila.get("texto"):
            d.text((int(150 * s), y0 + int(72 * s)), fila["texto"], font=fuente("Bold", 24 * s), fill=(170, 178, 188, 255))
        ang = math.radians(float(fila.get("angulo", 0)))
        pts = perfil_naca()
        cx, cy, cl = w - int(250 * s), y0 + hf * 0.68, 200 * s
        poly = []
        for x, y in pts:
            xr, yr = (x - 0.25) * cl, -y * cl
            poly.append((cx + xr * math.cos(ang) - yr * math.sin(ang), cy + xr * math.sin(ang) + yr * math.cos(ang)))
        for k in range(0, int(w - 300 * s), int(14 * s)):  # línea del viento
            d.line([(int(150 * s) + k, cy), (int(150 * s) + k + int(7 * s), cy)], fill=(120, 128, 138, 255), width=max(1, int(2 * s)))
        d.polygon(poly, fill=(240, 240, 236, 255))
        if fila.get("angulo") is not None:
            d.text((cx + 110 * s, cy - 50 * s), f"{fila['angulo']}°", font=fuente("Bold", 26 * s), fill=hexrgb(acento), anchor="mm")
    return im


def capas_lluvia(W, H, n=8, semilla=4):
    rng = random.Random(semilla)
    capas = []
    gotas = [(rng.uniform(0, W), rng.uniform(0, H), rng.uniform(0.5, 1.0)) for _ in range(int(W * H / 5000))]
    for k in range(n):
        im = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        d = ImageDraw.Draw(im)
        for (x, y, z) in gotas:
            yy = (y + k * H / n * 0.9 * z) % H
            xx = (x + k * W / n * 0.12 * z) % W
            L = 28 * z * W / 1080
            d.line([(xx, yy), (xx - L * 0.22, yy + L)], fill=(210, 220, 235, int(90 * z)), width=max(1, int(2 * z)))
        capas.append(im)
    return capas


# ---------------------------------------------------------------- subtítulos karaoke

def grupos_palabras(palabras, max_car=24, max_pal=5):
    grupos, act = [], []
    for w in palabras:
        txt = " ".join(x[0] for x in act + [w])
        if act and (len(txt) > max_car or len(act) >= max_pal or re.search(r"[.!?;:]$", act[-1][0])):
            grupos.append(act); act = []
        act.append(w)
    if act:
        grupos.append(act)
    return grupos


def dibujar_karaoke(lienzo, grupo, t, acento):
    W, H = lienzo.size
    v = H > W
    s = W / (1080 if v else 1920)
    f = fuente("Black", (52 if v else 46) * s)
    d = ImageDraw.Draw(lienzo)
    esp = d.textlength(" ", font=f)
    anchos = [d.textlength(w[0], font=f) for w in grupo]
    total = sum(anchos) + esp * (len(grupo) - 1)
    if total > W * 0.9:
        f = fuente("Black", f.size * W * 0.9 / total)
        esp = d.textlength(" ", font=f)
        anchos = [d.textlength(w[0], font=f) for w in grupo]
        total = sum(anchos) + esp * (len(grupo) - 1)
    x = (W - total) / 2
    y = H * (0.66 if v else 0.86)
    for (w, t0, t1), aw in zip(grupo, anchos):
        if t >= t1:
            col = (255, 255, 255, 255)
        elif t >= t0:
            col = (255, 255, 255, 255)
        else:
            col = (165, 172, 182, 255)
        for dx, dy in ((0, 3), (2, 3), (-2, 3)):
            d.text((x + dx, y + dy), w, font=f, fill=(0, 0, 0, 150), anchor="ls")
        d.text((x, y), w, font=f, fill=col, anchor="ls")
        if t0 <= t < t1 + 0.05:
            d.rectangle([x, y + 8 * s, x + aw, y + 13 * s], fill=hexrgb(acento))
        x += aw + esp


def dibujar_gancho(lienzo, texto, t, acento):
    """Texto grande de los 2 primeros segundos (el gancho), centrado, con caja oscura."""
    import textwrap
    W, H = lienzo.size
    s = W / (1080 if H > W else 1920)
    lineas = textwrap.wrap(texto.upper(), 18 if H > W else 30)[:4]
    f = fuente("Black", (74 if H > W else 64) * s)
    d = ImageDraw.Draw(lienzo)
    alto_l = f.size * 1.18
    y0 = H * 0.30 - alto_l * len(lineas) / 2
    a = int(255 * min(1, t / 0.15)) if t < 2.4 else int(255 * max(0, (2.6 - t) / 0.2))
    caja = Image.new("RGBA", lienzo.size, (0, 0, 0, 0))
    dc = ImageDraw.Draw(caja)
    ancho = max(d.textlength(l, font=f) for l in lineas) if lineas else 0
    dc.rounded_rectangle([(W - ancho) / 2 - 34 * s, y0 - 26 * s, (W + ancho) / 2 + 34 * s, y0 + alto_l * len(lineas) + 18 * s],
                         radius=int(18 * s), fill=(8, 12, 20, int(a * 0.78)))
    dc.rectangle([(W - ancho) / 2 - 34 * s, y0 + alto_l * len(lineas) + 12 * s, (W + ancho) / 2 + 34 * s,
                  y0 + alto_l * len(lineas) + 18 * s], fill=hexrgb(acento, a))
    for k, l in enumerate(lineas):
        dc.text((W / 2, y0 + k * alto_l), l, font=f, fill=(255, 255, 255, a), anchor="ma")
    lienzo.alpha_composite(caja)


def dibujar_sub_palabra(lienzo, grupo, t, acento):
    """Subtítulo de una sola palabra, enorme y centrado (estilo 'palabra a palabra')."""
    W, H = lienzo.size
    s = W / (1080 if H > W else 1920)
    actual = None
    for w in grupo:
        if w[1] - 0.03 <= t:
            actual = w
    if actual is None:
        return
    txt = actual[0].upper()
    f = fuente("Black", 96 * s)
    d = ImageDraw.Draw(lienzo)
    while d.textlength(txt, font=f) > W * 0.86 and f.size > 30:
        f = fuente("Black", f.size * 0.9)
    k = ease((t - actual[1]) / 0.08) if t >= actual[1] else 0
    y = H * 0.64 - 10 * s * (1 - k)
    col = hexrgb(acento) if re.search(r"\d", txt) or len(txt) >= 8 else (255, 255, 255, 255)
    d.text((W / 2, y), txt, font=f, fill=col, anchor="ms", stroke_width=max(3, int(7 * s)), stroke_fill=(0, 0, 0, 255))


def dibujar_sub_caja(lienzo, grupo, t, acento):
    """Subtítulo en caja blanca con letra negra; la palabra que suena, en el color de acento."""
    W, H = lienzo.size
    s = W / (1080 if H > W else 1920)
    f = fuente("Black", 46 * s)
    d = ImageDraw.Draw(lienzo)
    esp = d.textlength(" ", font=f)
    anchos = [d.textlength(w[0], font=f) for w in grupo]
    total = sum(anchos) + esp * (len(grupo) - 1)
    if total > W * 0.84:
        f = fuente("Black", f.size * W * 0.84 / total)
        esp = d.textlength(" ", font=f)
        anchos = [d.textlength(w[0], font=f) for w in grupo]
        total = sum(anchos) + esp * (len(grupo) - 1)
    x = (W - total) / 2
    y = H * 0.70
    pad = 18 * s
    d.rounded_rectangle([x - pad, y - f.size - pad * 0.6, x + total + pad, y + pad * 0.9], radius=int(10 * s),
                        fill=(255, 255, 255, 240))
    for (w, t0, t1), aw in zip(grupo, anchos):
        col = hexrgb(acento) if t0 <= t < t1 + 0.05 else (17, 20, 24, 255)
        d.text((x, y), w, font=f, fill=col, anchor="ls")
        x += aw + esp


def capa_hud(W, H, acento):
    """Marco tipo HUD de cabina: esquinas, horizonte y cintas laterales (la parte fija)."""
    im = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    s = W / (1080 if H > W else 1920)
    c = (120, 255, 170, 150)
    g = max(2, int(3 * s))
    m, L = int(40 * s), int(70 * s)
    for (x, y, dx, dy) in ((m, m + int(200 * s), 1, 1), (W - m, m + int(200 * s), -1, 1),
                           (m, H - m - int(120 * s), 1, -1), (W - m, H - m - int(120 * s), -1, -1)):
        d.line([(x, y), (x + dx * L, y)], fill=c, width=g)
        d.line([(x, y), (x, y + dy * L)], fill=c, width=g)
    cy = H * 0.47
    d.line([(W * 0.40, cy), (W * 0.47, cy)], fill=c, width=g)
    d.line([(W * 0.53, cy), (W * 0.60, cy)], fill=c, width=g)
    d.ellipse([W / 2 - 6 * s, cy - 6 * s, W / 2 + 6 * s, cy + 6 * s], outline=c, width=g)
    f = fuente("Bold", 18 * s)
    d.text((m + 6 * s, H * 0.36), "SPD", font=f, fill=c)
    d.text((W - m - 6 * s, H * 0.36), "ALT", font=f, fill=c, anchor="ra")
    return im


def cinta_hud(W, H, t, lado, velocidad):
    """Cinta de números que se desplaza (velocidad o altitud) dibujada en cada fotograma."""
    s = W / (1080 if H > W else 1920)
    im = Image.new("RGBA", (int(110 * s), int(H * 0.22)), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    c = (120, 255, 170, 170)
    f = fuente("Bold", 17 * s)
    paso = 34 * s
    base = (t * velocidad) % paso
    for k in range(-1, int(im.height / paso) + 2):
        y = k * paso + base
        d.line([(0 if lado == "i" else im.width - 18 * s, y), (18 * s if lado == "i" else im.width, y)], fill=c, width=2)
        if k % 2 == 0:
            n = int((t * velocidad / paso) - k) * 10 + 2000
            d.text((24 * s if lado == "i" else im.width - 24 * s, y), str(abs(n)), font=f, fill=c,
                   anchor="lm" if lado == "i" else "rm")
    return im


def capa_cine(W, H):
    """Bandas negras arriba y abajo, como en una película."""
    im = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    b = int(H * 0.085)
    d.rectangle([0, 0, W, b], fill=(0, 0, 0, 255))
    d.rectangle([0, H - b, W, H], fill=(0, 0, 0, 255))
    return im


def capas_grano(W, H, n=6):
    """Grano de película (pocas capas que se repiten)."""
    rng = np.random.default_rng(3)
    capas = []
    for _ in range(n):
        ruido = rng.integers(0, 255, (H // 2, W // 2), dtype=np.uint8)
        arr = np.zeros((H // 2, W // 2, 4), np.uint8)
        arr[..., :3] = ruido[..., None]
        arr[..., 3] = 22
        capas.append(Image.fromarray(arr, "RGBA").resize((W, H), Image.NEAREST))
    return capas


# Plantillas: cada vídeo sale con una combinación distinta de subtítulos, marco, tarjeta, color y sonido
PLANTILLAS = {
    "clasico":    {"subs": "karaoke", "capa": "ninguna", "tarjeta": "crema",  "color": "neutro",     "musica": "rumor"},
    "cabina_hud": {"subs": "palabra", "capa": "hud",     "tarjeta": "oscura", "color": "frio",       "musica": "pulso"},
    "pelicula":   {"subs": "caja",    "capa": "cine",    "tarjeta": "oscura", "color": "calido",     "musica": "viento"},
    "archivo":    {"subs": "karaoke", "capa": "grano",   "tarjeta": "crema",  "color": "documental", "musica": "rumor"},
    "noche":      {"subs": "palabra", "capa": "cine",    "tarjeta": "oscura", "color": "nocturno",   "musica": "pulso"},
    "radar":      {"subs": "caja",    "capa": "hud",     "tarjeta": "crema",  "color": "neutro",     "musica": "viento"},
}

MUSICAS = {
    "rumor": "anoisesrc=color=brown:amplitude=0.7:r=44100,lowpass=f=300,highpass=f=40,volume=0.15",
    "pulso": "sine=frequency=55:sample_rate=44100,tremolo=f=1.7:d=0.85,volume=0.22",
    "viento": "anoisesrc=color=pink:amplitude=0.5:r=44100,bandpass=f=500:width_type=o:w=2,tremolo=f=0.2:d=0.7,volume=0.10",
}


# ---------------------------------------------------------------- montaje

def unir_segmentos(dir_frames, tarea_id, destino):
    segs = sorted(glob.glob(os.path.join(dir_frames, f"seg_{tarea_id}_*.mp4")))
    if not segs:  # un trabajador de render no terminó: fondo liso en vez de perder el vídeo
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=0x1B2433:s=720x1280:r=24",
                        "-t", "1", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(destino)], check=True)
        return {}
    lista = destino.with_suffix(".txt")
    lista.write_text("".join(f"file '{os.path.abspath(s)}'\n" for s in segs))
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(lista),
                    "-c", "copy", str(destino)], check=True)
    anclas = {}
    for a in sorted(glob.glob(os.path.join(dir_frames, f"anclas_{tarea_id}_*.json"))):
        anclas.update({int(k): v for k, v in json.load(open(a)).items()})
    return anclas


ESTILOS_COLOR = {
    "neutro": "",
    "frio": "colorbalance=bs=0.06:bm=0.03,eq=contrast=1.06:saturation=0.92",
    "calido": "colorbalance=rs=0.05:rm=0.02:bs=-0.04,eq=contrast=1.05:saturation=1.05",
    "documental": "eq=contrast=1.12:saturation=0.8:brightness=-0.02",
    "nocturno": "eq=contrast=1.08:brightness=-0.03,colorbalance=bs=0.08",
}


def montar(escenas, orient, dir_frames, salida, cfg, tmp, fps=24, W=None, H=None, estilo="neutro", plantilla=None):
    """escenas: lista de dicts con tarea_id, frames, audio, palabras [(w,t0,t1)], tarjeta,
    etiquetas, tormenta, puntos, comparacion, cierre. Devuelve la ruta del mp4."""
    tmp = Path(tmp); tmp.mkdir(parents=True, exist_ok=True)
    if W is None:
        W, H = (1920, 1080) if orient == "h" else (1080, 1920)
    acento = cfg["colores"]["acento"]
    s = W / (1080 if H > W else 1920)
    pl = dict(PLANTILLAS["clasico"], **(plantilla or {}))
    if plantilla:
        estilo = pl.get("color", estilo)
    marca = capa_marca(W, H, cfg["canal"], acento)
    vineta = capa_vineta(W, H)
    hud = capa_hud(W, H, acento) if pl["capa"] == "hud" else None
    cine = capa_cine(W, H) if pl["capa"] == "cine" else None
    grano = capas_grano(W, H) if pl["capa"] == "grano" else None
    oscura = pl["tarjeta"] == "oscura"
    dibujar_sub = {"palabra": dibujar_sub_palabra, "caja": dibujar_sub_caja}.get(pl["subs"], dibujar_karaoke)
    lluvia = None
    video_mudo = tmp / f"mudo_{orient}.mp4"
    enc = subprocess.Popen(["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
                            "-s", f"{W}x{H}", "-r", str(fps), "-i", "-", "-c:v", "libx264", "-preset", "medium",
                            "-crf", "19", "-pix_fmt", "yuv420p", str(video_mudo)], stdin=subprocess.PIPE)
    tarjeta_prev = None
    ultimo = bytes(W * H * 3)
    rng = random.Random(7)
    for i, e in enumerate(escenas):
        base = tmp / f"base_{e['tarea_id']}.mp4"
        anclas = unir_segmentos(dir_frames, e["tarea_id"], base)
        nf = e["frames"]
        filtro = f"scale={W}:{H}:flags=lanczos" + ("," + ESTILOS_COLOR[estilo] if ESTILOS_COLOR.get(estilo) else "")
        prueba = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", str(base), "-vf", filtro, "-frames:v", "1",
                                 "-f", "null", "-"], capture_output=True)
        if prueba.returncode != 0:  # si el filtro de color falla, sin color: nunca un vídeo en negro
            filtro = f"scale={W}:{H}:flags=lanczos"
        dec = subprocess.Popen(["ffmpeg", "-loglevel", "error", "-i", str(base), "-vf",
                                filtro, "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                               stdout=subprocess.PIPE)
        tj = e.get("tarjeta") or {}
        clave_tj = (tj.get("etiqueta"), tj.get("titulo"))
        animar_tj = clave_tj != tarjeta_prev and bool(tj.get("titulo"))
        tarjeta_prev = clave_tj
        m = re.match(r"^\s*([\d.,]+)(.*)$", tj.get("titulo", "") or "")
        img_tj = tarjeta(W, H, tj.get("etiqueta", ""), tj["titulo"], acento, oscura=oscura) if tj.get("titulo") else None
        grupos = grupos_palabras(e.get("palabras") or [])
        etiq = [(x, etiqueta_png(x["texto"], s)) for x in (e.get("etiquetas") or []) if x.get("texto")]
        puntos = [(f"p{k}", etiqueta_png(p.get("nombre", ""), s, "#E8772E", "#FFFFFF"))
                  for k, p in enumerate(e.get("puntos") or []) if p.get("nombre")]
        comp = tarjeta_comparacion(W, H, e["comparacion"], acento) if e.get("comparacion") else None
        if e.get("tormenta") and lluvia is None:
            lluvia = capas_lluvia(W, H)
        rayos = set()
        if e.get("tormenta"):
            for _ in range(max(1, nf // 120)):
                f0 = rng.randrange(10, max(11, nf - 10))
                rayos |= {f0, f0 + 1, f0 + 4}
        for f in range(nf):
            raw = dec.stdout.read(W * H * 3)
            if len(raw) < W * H * 3:
                raw = ultimo
            ultimo = raw
            t = f / fps
            fr = Image.frombuffer("RGB", (W, H), raw, "raw", "RGB", 0, 1).convert("RGBA")
            if f in rayos:
                fr = Image.blend(fr, Image.new("RGBA", (W, H), (230, 235, 255, 255)), 0.45)
            if lluvia and e.get("tormenta"):
                fr.alpha_composite(lluvia[f % len(lluvia)])
            fr.alpha_composite(vineta)
            if grano:
                fr.alpha_composite(grano[f % len(grano)])
            if hud is not None:
                fr.alpha_composite(hud)
                ci_ = cinta_hud(W, H, t + i * 3, "i", 60)
                fr.alpha_composite(ci_, (int(60 * s), int(H * 0.38)))
                cd_ = cinta_hud(W, H, t + i * 3, "d", 25)
                fr.alpha_composite(cd_, (W - cd_.width - int(60 * s), int(H * 0.38)))
            if cine is not None:
                fr.alpha_composite(cine)
            fr.alpha_composite(marca)
            # etiquetas sobre piezas
            a = anclas.get(f + 1, {})
            for k, (x, im) in enumerate(etiq):
                pos = a.get(x.get("parte", ""))
                if not pos or not pos[2] or t < 0.6 + 0.25 * k:
                    continue
                alpha = ease((t - 0.6 - 0.25 * k) / 0.3)
                px, py = pos[0] * W, pos[1] * H
                lado = -1 if px > W * 0.55 else 1
                lx = px + lado * 110 * s - (im.width if lado < 0 else 0)
                ly = py - 150 * s - k * 60 * s
                d = ImageDraw.Draw(fr)
                d.ellipse([px - 7 * s, py - 7 * s, px + 7 * s, py + 7 * s], fill=(255, 255, 255, int(255 * alpha)), outline=(20, 20, 20, 255))
                ex = lx + (im.width if lado < 0 else 0)
                d.line([(px, py), (ex, ly + im.height / 2)], fill=(255, 255, 255, int(230 * alpha)), width=max(2, int(3 * s)))
                if alpha >= 0.99:
                    fr.alpha_composite(im, (int(lx), int(ly)))
                else:
                    tmpim = im.copy(); tmpim.putalpha(tmpim.getchannel("A").point(lambda v: int(v * alpha)))
                    fr.alpha_composite(tmpim, (int(lx), int(ly)))
            for (nombre, im) in puntos:
                pos = a.get(nombre)
                if pos and pos[2] and t > 0.5:
                    px, py = pos[0] * W, pos[1] * H
                    fr.alpha_composite(im, (int(px - im.width / 2), int(py - im.height - 18 * s)))
            # tarjeta de título
            if img_tj is not None:
                x0, y0 = int(46 * s), int((205 if H > W else 100) * s)
                if animar_tj and t < 0.5:
                    k = ease(t / 0.45)
                    x0 = int(-img_tj.width + (x0 + img_tj.width) * k)
                if m and animar_tj and t < 1.1 and t >= 0.0:
                    # cifra que cuenta hasta el valor
                    try:
                        val = float(m.group(1).replace(".", "").replace(",", "."))
                        dec_n = len(m.group(1).split(",")[1]) if "," in m.group(1) else 0
                        cur = val * ease(t / 1.0)
                        txt = (f"{cur:,.{dec_n}f}").replace(",", "X").replace(".", ",").replace("X", ".") + m.group(2)
                        img = tarjeta(W, H, tj.get("etiqueta", ""), tj["titulo"], acento, numero=txt, oscura=oscura)
                    except ValueError:
                        img = img_tj
                else:
                    img = img_tj
                fr.alpha_composite(img, (max(x0, -img.width), y0))
            if comp is not None and t > 0.3:
                k = ease((t - 0.3) / 0.4)
                ci = comp if k >= 0.99 else comp.copy()
                if k < 0.99:
                    ci.putalpha(ci.getchannel("A").point(lambda v: int(v * k)))
                fr.alpha_composite(ci, ((W - comp.width) // 2, int(H * (0.24 if H > W else 0.18))))
            if e.get("cierre"):
                d = ImageDraw.Draw(fr)
                d.text((W / 2, H * 0.45), cfg.get("usuario_instagram", ""), font=fuente("Black", 64 * s),
                       fill=hexrgb(acento), anchor="mm")
            if e.get("gancho") and t < 2.6:
                dibujar_gancho(fr, e["gancho"], t, acento)
                enc.stdin.write(fr.convert("RGB").tobytes())
                continue
            for g in grupos:
                if g[0][1] - 0.05 <= t < (g[-1][2] + 0.25):
                    dibujar_sub(fr, g, t, acento)
                    break
            enc.stdin.write(fr.convert("RGB").tobytes())
        dec.stdout.close(); dec.wait()
    enc.stdin.close(); enc.wait()
    # audio: cada escena rellenada con silencio hasta su duración exacta
    entradas, filtros = [], []
    for i, e in enumerate(escenas):
        entradas += ["-i", str(e["audio"])]
        filtros.append(f"[{i}:a]aresample=44100,apad,atrim=0:{e['frames'] / fps:.4f}[a{i}]")
    filtros.append("".join(f"[a{i}]" for i in range(len(escenas))) + f"concat=n={len(escenas)}:v=0:a=1[voz]")
    # fondo: rumor grave de cabina muy bajito, para que el vídeo no suene "vacío"
    total = sum(e["frames"] for e in escenas) / fps
    filtros.append(f"{MUSICAS.get(pl['musica'], MUSICAS['rumor'])},"
                   f"atrim=0:{total:.3f},afade=t=in:d=1,afade=t=out:st={max(total - 1.5, 0):.3f}:d=1.5[ruido]")
    filtros.append("[voz][ruido]amix=inputs=2:duration=first:normalize=0[aout]")
    audio = tmp / f"audio_{orient}.m4a"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *entradas, "-filter_complex", ";".join(filtros),
                    "-map", "[aout]", "-c:a", "aac", "-b:a", "160k", str(audio)], check=True)
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(video_mudo), "-i", str(audio), "-c:v", "copy",
                    "-c:a", "copy", "-shortest", "-movflags", "+faststart", str(salida)], check=True)
    return salida


def miniatura(video, titulo, destino, acento):
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", "1.5", "-i", str(video), "-frames:v", "1",
                    str(destino)], check=True)
    im = Image.open(destino).convert("RGBA")
    if im.height > im.width:  # vídeo vertical: miniatura 9:16
        im = im.resize((720, 1280))
    else:
        im = im.resize((1280, 720))
    W, H = im.size
    capa = Image.new("RGBA", im.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(capa)
    for y in range(H):
        d.line([(0, y), (W, y)], fill=(5, 10, 20, int(190 * max(0, (y - H * 0.45) / (H * 0.55)))))
    im = Image.alpha_composite(im, capa)
    d = ImageDraw.Draw(im)
    import textwrap
    lineas = textwrap.wrap(titulo.upper(), 22 if W > H else 14)[:4]
    f = fuente("Black", 78 if W > H else 70)
    y = H - 20 - 92 * len(lineas)
    for ln in lineas:
        d.text((52, y + 4), ln, font=f, fill=(0, 0, 0, 200))
        d.text((48, y), ln, font=f, fill=(255, 255, 255, 255))
        y += 92
    d.rectangle([48, y - 8, 160, y], fill=hexrgb(acento))
    im.convert("RGB").save(destino)
    return destino


# ---------------------------------------------------------------- carrusel de fotos (1080x1350)

def componer_slide(base_jpg, slide, i, n, cfg, destino):
    """Una diapositiva del carrusel: fotograma 3D + degradado + título + texto + contador."""
    import textwrap
    W, H = 1080, 1350
    acento = cfg["colores"]["acento"]
    im = Image.open(base_jpg).convert("RGB").resize((W, H), Image.LANCZOS).convert("RGBA")
    capa = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(capa)
    portada, final = i == 0, i == n - 1
    inicio = int(H * (0.45 if portada else 0.52))
    for y in range(inicio, H):
        a = int(225 * ((y - inicio) / (H - inicio)) ** 0.8)
        d.line([(0, y), (W, y)], fill=(6, 10, 18, a))
    for y in range(0, 200):
        d.line([(0, y), (W, y)], fill=(6, 10, 18, int(120 * (1 - y / 200))))
    im = Image.alpha_composite(im, capa)
    d = ImageDraw.Draw(im)
    d.text((54, 52), " ".join(cfg["canal"].upper()), font=fuente("Black", 24), fill=(255, 255, 255, 235))
    d.rectangle([54, 88, 96, 93], fill=hexrgb(acento))
    if not portada:
        d.text((W - 54, 52), f"{i + 1}/{n}", font=fuente("Bold", 28), fill=(255, 255, 255, 220), anchor="ra")
    titulo = (slide.get("titulo") or "").strip()
    texto = (slide.get("texto") or "").strip()
    if portada:
        f = fuente("Black", 92)
        lineas = textwrap.wrap(titulo.upper(), 16)[:5]
        y = H - 170 - len(lineas) * 104
        for l in lineas:
            d.text((60, y), l, font=f, fill=(255, 255, 255, 255))
            y += 104
        d.rectangle([60, y + 14, 180, y + 22], fill=hexrgb(acento))
        d.text((W - 60, H - 70), "DESLIZA  >>", font=fuente("Black", 34), fill=hexrgb(acento), anchor="rs")
    else:
        if slide.get("etiqueta"):
            d.text((60, H - 520), slide["etiqueta"].upper(), font=fuente("Bold", 30), fill=hexrgb(acento))
        f_t = fuente("Black", 64)
        lin_t = textwrap.wrap(titulo, 24)[:3]
        y = H - 470
        for l in lin_t:
            d.text((60, y), l, font=f_t, fill=(255, 255, 255, 255))
            y += 74
        f_x = fuente("Bold", 38)
        for l in textwrap.wrap(texto, 44)[:6]:
            d.text((60, y + 18), l, font=f_x, fill=(225, 231, 238, 255))
            y += 50
        if final:
            d.text((60, H - 110), cfg.get("usuario_instagram", ""), font=fuente("Black", 46), fill=hexrgb(acento))
            d.text((60, H - 60), "Síguenos y guárdalo para no perderlo", font=fuente("Bold", 30), fill=(255, 255, 255, 230))
    im.convert("RGB").save(destino, quality=92)
    return destino
