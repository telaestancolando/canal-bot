"""
Canal de aviación: dos vídeos al día (03:00 y 15:00, hora de España).

Calendario semanal (config.json -> "calendario_aviacion"):
  lunes accidentes (serie de 2 partes: parte 1 a las 03:00, parte 2 a las 15:00),
  miércoles aerodinámica (avión a las 03:00, helicóptero a las 15:00), resto de días
  temas generales, aviones legendarios e historias de supervivencia.

Los temas están elegidos a mano en temas.json (calidad controlada). La información sale de
Wikipedia (español + inglés) y TODAS las cifras del guion se verifican contra ese texto.
Reutiliza de bot.py la voz, la verificación, los gráficos, el montaje y la publicación.

Modo prueba: python aviacion.py --prueba
"""
import datetime as dt
import json
import os
import re
import sys
import time

import requests
from pathlib import Path

import bot

CFG = bot.CFG
TEMAS = json.loads((bot.RAIZ / "temas.json").read_text(encoding="utf-8"))
ESTADO = bot.RAIZ / "estado_aviacion.json"
SERIE_RUTA = bot.RAIZ / "serie.json"
PRUEBA = "--prueba" in sys.argv
log = bot.log
UA = {"User-Agent": "canal-bot/1.0 (divulgacion aviacion; contacto en GitHub)"}


# ---------------------------------------------------------------- Estado (qué se ha publicado)
def leer_estado():
    if ESTADO.exists():
        return json.loads(ESTADO.read_text(encoding="utf-8"))
    return {"usados": [], "pendiente": None}


def guardar_estado(e):
    ESTADO.write_text(json.dumps(e, ensure_ascii=False, indent=2), encoding="utf-8")


def turno():
    """'manana' (vídeo de las 03:00), 'tarde' (carrusel de las 15:00) o 'noche' (vídeo de las 20:00)."""
    forzado = os.environ.get("TURNO", "").strip()
    if forzado in ("manana", "tarde", "noche"):
        return forzado
    h = dt.datetime.utcnow().hour
    return "manana" if h < 9 else ("tarde" if h < 16 else "noche")


# ---------------------------------------------------------------- Wikipedia
def wikipedia(ref):
    """ref = 'es:Título' o 'en:Title'. Busca el artículo y devuelve (texto, url)."""
    idioma, consulta = ref.split(":", 1)
    api = f"https://{idioma}.wikipedia.org/w/api.php"
    r = requests.get(api, headers=UA, timeout=60, params={
        "action": "query", "list": "search", "srsearch": consulta, "srlimit": 1, "format": "json"})
    res = r.json().get("query", {}).get("search", [])
    if not res:
        return "", None
    titulo = res[0]["title"]
    r = requests.get(api, headers=UA, timeout=60, params={
        "action": "query", "prop": "extracts", "explaintext": 1, "titles": titulo,
        "format": "json", "redirects": 1})
    paginas = r.json()["query"]["pages"]
    texto = next(iter(paginas.values())).get("extract", "")
    # quitar secciones que no aportan
    for corte in ("\n== Véase también", "\n== Referencias", "\n== See also", "\n== References", "\n== Notes"):
        texto = texto.split(corte)[0]
    url = f"https://{idioma}.wikipedia.org/wiki/{titulo.replace(' ', '_')}"
    return texto, url


def reunir_fuentes(refs):
    textos, urls = [], []
    for ref in refs:
        try:
            t, u = wikipedia(ref)
        except Exception as ex:
            log("Wikipedia falló:", ref, ex)
            continue
        if t:
            textos.append(f"### FUENTE: {u}\n{t[:14000]}")
            urls.append(u)
    return "\n\n".join(textos), urls


# ---------------------------------------------------------------- Aprendizaje (qué funciona mejor)
def ig_base_token():
    token = os.environ.get("IG_TOKEN", "").strip()
    base = (f"https://graph.facebook.com/{CFG['version_api_instagram']}" if token.startswith("EAA")
            else f"https://graph.instagram.com/{CFG['version_api_instagram']}")
    return base, token


def actualizar_metricas(estado):
    """Lee likes y comentarios de los Reels publicados (de más de 36 h) y los guarda en el estado."""
    base, token = ig_base_token()
    if not token:
        return
    ahora = dt.datetime.utcnow()
    for p in estado.get("publicados", []):
        edad = (ahora - dt.datetime.fromisoformat(p["fecha"])).total_seconds() / 3600
        if edad < 36 or edad > 24 * 30:
            continue
        try:
            r = requests.get(f"{base}/{p['id']}", params={"fields": "like_count,comments_count",
                                                         "access_token": token}, timeout=30).json()
            if "like_count" in r or "comments_count" in r:
                # un comentario vale más que un like: indica más interés
                p["score"] = r.get("like_count", 0) + 3 * r.get("comments_count", 0)
        except Exception as ex:
            log("No se pudieron leer métricas:", ex)


def pesos_categorias(estado):
    """Media de engagement por categoría. Devuelve None si aún no hay datos suficientes."""
    sumas, cuentas = {}, {}
    for p in estado.get("publicados", []):
        if "score" in p:
            sumas[p["categoria"]] = sumas.get(p["categoria"], 0) + p["score"]
            cuentas[p["categoria"]] = cuentas.get(p["categoria"], 0) + 1
    con_datos = [c for c in cuentas if cuentas[c] >= 2]
    if len(con_datos) < 3:
        return None
    medias = {c: sumas[c] / cuentas[c] for c in con_datos}
    log("Engagement medio por categoría:", {c: round(m, 1) for c, m in medias.items()})
    return medias


def categoria_por_rendimiento(estado, por_defecto):
    """Más vídeos de lo que mejor funciona, pero siempre un poco de todo (al menos 8 % cada una)."""
    import random
    medias = pesos_categorias(estado)
    if not medias:
        return por_defecto
    cats = list(TEMAS.keys())
    media_global = sum(medias.values()) / len(medias)
    w = {c: medias.get(c, media_global) + 1 for c in cats}
    total = sum(w.values())
    probs = {c: max(w[c] / total, 0.08) for c in cats}
    rnd = random.Random(f"{dt.date.today()}-{turno()}")
    if rnd.random() < 0.65:  # casi siempre se respeta el calendario, para que haya variedad de temas
        return por_defecto
    eleccion = rnd.choices(cats, weights=[probs[c] for c in cats])[0]
    log("Categoría elegida por rendimiento:", eleccion, {c: round(p, 2) for c, p in probs.items()})
    return eleccion


# ---------------------------------------------------------------- Público: comentarios y peticiones
def leer_comentarios(media_id, maximo=80):
    """Textos de los comentarios de una publicación (sin nombres de usuario)."""
    base, token = ig_base_token()
    if not token or not media_id:
        return []
    textos, url = [], f"{base}/{media_id}/comments"
    params = {"fields": "text", "limit": 50, "access_token": token}
    try:
        while url and len(textos) < maximo:
            r = requests.get(url, params=params, timeout=30).json()
            textos += [c.get("text", "") for c in r.get("data", []) if c.get("text")]
            url, params = r.get("paging", {}).get("next"), None
    except Exception as ex:
        log("No se pudieron leer comentarios:", ex)
    return textos[:maximo]


def _norm(t):
    import unicodedata
    t = unicodedata.normalize("NFD", t.lower())
    return "".join(ch for ch in t if unicodedata.category(ch) != "Mn")


def registrar_peticiones(estado):
    """Lee los comentarios de los últimos vídeos y cuenta qué accidentes pide la gente.
    Lo que no está en la lista se guarda para proponer temas nuevos. Todo automático."""
    import re
    vistos = set(estado.setdefault("comentarios_vistos", []))
    pedidos = estado.setdefault("pedidos", {})
    sueltos = estado.setdefault("peticiones_libres", [])
    claves = {}
    for t in TEMAS.get("accidente", []):
        palabras = set()
        for f in t.get("fuentes", []):
            txt = _norm(f.split(":", 1)[-1])
            palabras |= {w for w in re.findall(r"[a-z0-9]+", txt) if len(w) >= 3 and w not in
                         {"vuelo", "flight", "airlines", "air", "accidente", "del", "los", "las", "crash", "de"}}
        palabras |= {w for w in re.findall(r"[a-z0-9]+", _norm(t["id"])) if len(w) >= 3}
        claves[t["id"]] = palabras
    for p in estado.get("publicados", [])[-12:]:
        for txt in leer_comentarios(p["id"]):
            import hashlib
            h = hashlib.md5((p["id"] + txt).encode()).hexdigest()[:16]
            if h in vistos:
                continue
            vistos.add(h)
            n = _norm(txt)
            tokens = set(re.findall(r"[a-z0-9]+", n))
            mejor = max(claves, key=lambda k: len(claves[k] & tokens), default=None)
            if mejor and len(claves[mejor] & tokens) >= 1 and any(len(w) >= 4 or w.isdigit() for w in claves[mejor] & tokens):
                if mejor not in estado.get("usados", []):
                    pedidos[mejor] = pedidos.get(mejor, 0) + 1
            elif re.search(r"\b(vuelo|accidente|flight|haz|hagan|habla|cuenta|podrias|podrías)\b", n) and len(txt) < 200:
                sueltos.append(txt[:200])
    estado["comentarios_vistos"] = list(vistos)[-3000:]
    estado["peticiones_libres"] = sueltos[-60:]
    if pedidos:
        log("Peticiones del público:", dict(sorted(pedidos.items(), key=lambda x: -x[1])[:8]))


def ampliar_temas(estado, categoria):
    """Si una categoría se queda sin temas, se piden nuevos a Gemini y se comprueba que Wikipedia los tiene."""
    existentes = [t["titulo"] for t in TEMAS[categoria]]
    p = f"""Propón 6 temas NUEVOS para vídeos de un canal de aviones y helicópteros, categoría "{categoria}".
Que interesen al gran público de España y Latinoamérica y que tengan artículo en Wikipedia.
Evita casos centrados en el suicidio de un piloto o en atentados terroristas.
No repitas ninguno de estos: {existentes}
{('Ten en cuenta lo que pide el público en los comentarios (prioriza lo que se repite): ' + json.dumps(estado.get('peticiones_libres', [])[-40:], ensure_ascii=False)) if categoria == 'accidente' else ''}
Devuelve JSON: {{"temas": [{{"id": "corto-sin-espacios", "titulo": "título atractivo",
"fuentes": ["es:Título exacto en Wikipedia en español", "en:Exact English Wikipedia title"]}}]}}"""
    try:
        nuevos = bot.gemini(p).get("temas", [])
    except Exception as ex:
        log("No se pudieron ampliar temas:", ex)
        return
    ids = {t["id"] for t in TEMAS[categoria]}
    for t in nuevos:
        if t.get("id") in ids or not t.get("fuentes"):
            continue
        texto, _ = reunir_fuentes(t["fuentes"])
        if len(texto) > 3000:
            estado.setdefault("temas_extra", {}).setdefault(categoria, []).append(t)
            TEMAS[categoria].append(t)
            log("Tema nuevo añadido:", t["titulo"])


# ---------------------------------------------------------------- Elección del tema
def elegir(estado, formato="video"):
    """Devuelve (categoria, tema, numero_de_parte, total_de_partes)."""
    pend = estado.get("pendiente")
    if pend and formato == "video":
        for t in TEMAS[pend["categoria"]]:
            if t["id"] == pend["id"]:
                return pend["categoria"], t, pend["parte"], _partes_de_antiguo(pend["categoria"], t)  # termina la serie ya empezada
    dia = CFG["calendario_aviacion"][dt.date.today().weekday()]
    categoria = (dia.get(turno()) or dia.get("manana")) if isinstance(dia, dict) else dia
    categoria = categoria_por_rendimiento(estado, categoria)
    if categoria not in TEMAS:
        categoria = "accidente"
    usado = lambda t: t["id"] in estado["usados"] or t["id"].rsplit("-", 1)[0] in estado["usados"]
    libres = [t for t in TEMAS[categoria] if not usado(t)]
    if len(libres) <= 2:
        ampliar_temas(estado, categoria)
        libres = [t for t in TEMAS[categoria] if not usado(t)]
    if not libres:  # se acabó la lista: vuelve a empezar
        estado["usados"] = [u for u in estado["usados"] if u not in {t["id"] for t in TEMAS[categoria]}]
        libres = TEMAS[categoria]
    tema = libres[0]
    pedidos = estado.get("pedidos", {})
    if pedidos:
        favorito = max(libres, key=lambda t: pedidos.get(t["id"], 0))
        if pedidos.get(favorito["id"], 0) > 0:
            log(f"Tema pedido por el público ({pedidos[favorito['id']]} peticiones): {favorito['titulo']}")
            tema = favorito
            pedidos.pop(favorito["id"], None)
    return categoria, tema, 1, partes_de(categoria, tema)


def partes_de(categoria, tema):
    return 1  # desde dic-2026: cada historia en un solo vídeo corto


def _partes_de_antiguo(categoria, tema):
    if "partes" in tema:
        return len(tema["partes"])
    return 2 if categoria == "accidente" else 1


# ---------------------------------------------------------------- Guion
NORMAS_AV = """
NORMAS (obligatorias):
- Usa SOLO datos que aparezcan en las FUENTES. Nada de memoria, nada inventado. Si un dato
  no está, no lo digas.
- Cifras con dígitos y formato español (1.250 metros, 3,5 toneladas). Si conviertes unidades
  (pies a metros, nudos a km/h) pon la operación en "calculos" usando solo cifras de las
  fuentes y estas constantes: {constantes}. En la narración di "unos" o "aproximadamente".
- Narrador único, hombre. Tono de buen documental contado de tú a tú: cercano, natural,
  seguro y preciso. Serio pero no frío. No intentes ser gracioso ni "guay": nada de jerga
  juvenil, exclamaciones exageradas, frikismo ni frases de youtuber. Nada de "en este vídeo
  vamos a ver", nada de saludos, nada de frases de relleno. El interés lo ponen los datos
  y la historia, no el tono.
- Accidentes: respeto absoluto a las víctimas, sin morbo ni detalles escabrosos, sin
  especular. Las causas, solo las que recoge la investigación oficial según las fuentes.
- No hagas preguntas al público tipo concurso ni le pidas que elija opciones.
- Habla de aviones y técnica; no opines de política.
- No anuncies otros vídeos ni días concretos ("el miércoles veremos..."), salvo el aviso de la parte 2 de una serie.
- Cada vídeo cuenta el tema COMPLETO: no lo dejes en una pregunta o en un "lo veremos otro día".
- El público es España y toda Latinoamérica: español neutro que se entienda en todos los
  países, sin expresiones solo de España (nada de "vale", "guay", "flipar", "vosotros").
  Da las distancias en kilómetros y metros, y la altitud también en pies.
"""


ESTRUCTURA_ELEGIDA = ""
ESTRUCTURAS = [
    "ESTRUCTURA: empieza por el momento crítico (flash-forward: \"a las 02:10 el avión empieza a caer...\"), corta y vuelve al principio para contar cómo se llegó ahí.",
    "ESTRUCTURA: cronológica minuto a minuto, con la hora en cada tarjeta, como una cuenta atrás hacia el momento crítico.",
    "ESTRUCTURA: desde la cabina, contado en segunda persona como si el espectador fuera el piloto (\"estás a los mandos...\").",
    "ESTRUCTURA: los errores en cadena: cada escena es un eslabón (\"primer error...\", \"segundo...\") hasta el desenlace.",
    "ESTRUCTURA: empieza con un dato o una pregunta que choque (\"un avión perfecto, una tripulación experta... y aun así\") y desvela la historia poco a poco.",
    "ESTRUCTURA: contado como una investigación: empieza por lo que encontraron los investigadores y reconstruye hacia atrás qué pasó.",
]

INTERACCION = {
    ("accidente", 1): """INTERACCIÓN (parte 1): termina con suspense y una pregunta ABIERTA al público, sin dar opciones,
por ejemplo "¿Tú qué crees que falló en esa cabina? Te leo en comentarios; la respuesta, en la parte 2".""",
    ("accidente", 2): """INTERACCIÓN (parte 2): la última escena invita a pedir el próximo caso: "¿Qué accidente quieres
que contemos? Escríbelo en los comentarios: los más pedidos salen primero." (es verdad: el bot los lee).""",
    ("accidente", 0): """INTERACCIÓN: termina invitando a pedir el próximo caso en comentarios ("los más pedidos salen primero").""",
}

GUIA_CATEGORIA = {
    "accidente": """ESTILO ACCIDENTE (el formato que mejor funciona en el canal, como el del AF447): narración en
presente y en segunda persona en los momentos clave ("son las 2 de la madrugada, estás a 11.000 metros..."),
ritmo de thriller, ambientación nocturna o de tormenta si la historia lo permite, frases cortas, la hora en
tarjetas ("02:10"), lo que se oía y se veía en la cabina según las fuentes, y la causa contada de forma que
cualquiera la entienda. La PRIMERA escena siempre muestra el avión o helicóptero de la historia en su momento más
dramático (toma "emergencia", "vuelo" de noche o en tormenta, "motor" en llamas...), nunca el globo. Después
cuenta la historia: quiénes eran y adónde iban (el "globo" con la ruta es opcional y nunca va primero), el despegue
y el vuelo normal, la primera señal de que algo va mal, la emergencia
(tomas "emergencia", "motor" con estado apagado o fuego, tormenta si la hubo), y en la parte de la investigación
"rayos_x" con la pieza culpable en rojo y tarjetas con las horas clave ("17:42"). Nunca muestres el impacto.""",
    "aerodinamica": """ESTILO PRINCIPIOS DE VUELO: explicación SENCILLA para cualquier persona, sin fórmulas ni palabras
técnicas sin explicar, con comparaciones de la vida diaria (la mano por la ventanilla del coche, un ventilador...).
Corto y claro: 50 a 90 segundos. Usa "ala_flujo", "heli_rotor", "heli_estacionario", "rayos_x" y "comparacion".""",
    "mitos": """ESTILO MITO O REALIDAD: plantea un mito muy extendido sobre los aviones (el gancho lo enuncia: "MITO: ..."),
deja un segundo de intriga y da el veredicto con lo que dicen las fuentes, explicado fácil y con un punto de humor
ligero y natural (sin hacerse el gracioso). Tarjetas "MITO" y "REALIDAD". Tomas variadas del avión, "rayos_x" para
enseñar la pieza que lo explica.""",
    "general": "ESTILO CURIOSIDAD: un hecho o historia de la aviación contado con ritmo, con el dato más sorprendente al principio.",
    "legendarios": """ESTILO AVIACIÓN MILITAR Y AVIONES LEGENDARIOS: por qué es especial y cómo funciona de verdad, explicado
fácil (p. ej. cómo un Chinook vuela con dos rotores que giran en sentidos opuestos, cómo gira y acelera un caza),
con datos de las fuentes y tomas espectaculares. Aeronave: "caza" para cazas, "heli_tandem" para el Chinook,
"heli_militar" para helicópteros militares y "c130" para aviones de transporte. Usa "rayos_x" para enseñar
la pieza clave (rotores, motor, alas) y "heli_rotor" o "ala_flujo" para explicar cómo vuela. Sin política.""",
    "empresas": """ESTILO EMPRESAS DE AVIACIÓN: la historia de una compañía (fabricante, aerolínea o de motores)
contada como una historia con giros: cómo empezó, la decisión arriesgada que la cambió todo, su avión o
helicóptero más famoso y un dato sorprendente de las fuentes. Tono neutral: ni publicidad ni críticas, sin
opinar si es buena o mala, sin cotizaciones ni cifras de bolsa. La primera escena muestra su aeronave más
famosa (p. ej. b747 o b737 para Boeing, a380 o a320 para Airbus, b737 para Ryanair, heli_medio para Airbus
Helicopters) en una toma espectacular; usa "pista", "despegue", "vuelo" y "cenital" con escenario "ciudad".""",
    "serie": """ESTILO SERIE POR CAPÍTULOS (EXCEPCIÓN a las normas de "vídeo completo" y "no anuncies otros vídeos"):
el narrador es el protagonista ficticio y habla en PRIMERA PERSONA, en pasado, como quien lo vivió y lo investigó
("aquella tarde me llamaron...", "cuando escuché la cinta..."). Todo lo que cuenta de los hechos (horas, frases de
radio, cifras, decisiones) sale de las FUENTES; el personaje solo aporta la voz y lo que sentía o pensaba, nunca
hechos nuevos ni personajes reales inventados. Nunca pongas palabras inventadas en boca de personas reales.
Si el capítulo no es el 1, la primera frase resume en 10 palabras dónde lo dejamos. Cuenta SOLO lo de este
capítulo, con detalle y emoción, y termina en suspense con la frase final indicada. Respeto total a las víctimas,
sin detalles escabrosos. La primera escena muestra un avión (nunca el globo). Aeronave "b747"; usa los colores
de la aerolínea de la que hable más el capítulo (KLM: azul claro y blanco; Pan Am: blanco con franja azul)
y el texto KLM o PAN AM. Escenario: terreno "montana" o "campo"; la niebla y la tarde: hora "atardecer".
El "gancho" empieza por "CAP. {n}:" y sigue con 4-7 palabras que enganchen.""",
    "supervivencia": "ESTILO SUPERVIVENCIA: historia real con tensión y final de esperanza, centrada en lo que hicieron bien las personas.",
}


def cuando_siguiente():
    return {"manana": "hoy a las 15:00", "tarde": "esta noche"}.get(turno(), "mañana a primera hora")


def escribir_guion(categoria, tema, parte, total, texto, urls, comentarios=None):
    import random
    global ESTRUCTURA_ELEGIDA
    ESTRUCTURA_ELEGIDA = random.choice(ESTRUCTURAS)
    log("Estructura del vídeo:", ESTRUCTURA_ELEGIDA[:70])
    if categoria == "serie":
        cap = tema["capitulo"]
        serie = (f"SERIE «{tema['serie']}», CAPÍTULO {parte} DE {total}: «{cap['titulo']}».\n"
                 f"PROTAGONISTA Y NARRADOR: {tema['protagonista']}.\n"
                 f"QUÉ CUENTA ESTE CAPÍTULO: {cap['resumen']}\n"
                 f"ÚLTIMA FRASE DEL CAPÍTULO (gancho, dila tal cual o casi): \"{cap['final']}\"\n"
                 + (f"Lo que se contó en el capítulo anterior: {tema['anterior']}\n" if tema.get("anterior") else ""))
        titulo_parte = f" | Cap. {parte}/{total}"
    elif total > 1:
        enfoque = tema.get("partes", [None, None])[parte - 1] if "partes" in tema else None
        if categoria == "accidente" and not enfoque:
            enfoque = ("PARTE 1: el contexto, el avión, la tripulación y el vuelo minuto a minuto hasta "
                       "el momento crítico. Termina en suspense, justo antes del desenlace."
                       if parte == 1 else
                       "PARTE 2: qué pasó exactamente, la investigación, las causas oficiales y qué cambió "
                       "en la aviación después. Empieza con un resumen de 15 segundos de la parte 1.")
        serie = (f"Es la PARTE {parte} de {total}. Enfoque: {enfoque}. "
                 + (f"Al final, deja el gancho: 'La parte 2, {cuando_siguiente()}'." if parte == 1 else
                    "Menciona al principio que es la segunda parte."))
        titulo_parte = f" (Parte {parte})"
    else:
        serie, titulo_parte = "Vídeo único, completo.", ""
    publico = ""
    if comentarios and categoria == "serie":
        publico = ("\nCOMENTARIOS DEL PÚBLICO EN EL CAPÍTULO ANTERIOR (anónimos): " + json.dumps(comentarios[:40], ensure_ascii=False) +
                   "\nSi hay algo que mucha gente comenta o pregunta y tiene respuesta en las FUENTES, el narrador lo menciona en "
                   "una frase natural al principio (\"muchos me preguntan...\" o \"muchos creen que...\"). Sin nombres de usuario.\n")
    elif comentarios:
        publico = ("\nCOMENTARIOS DEL PÚBLICO EN LA PARTE 1 (anónimos): " + json.dumps(comentarios[:40], ensure_ascii=False) +
                   "\nEn la primera o segunda escena, menciona en una frase natural lo que más gente pensaba que había pasado "
                   "(\"muchos en los comentarios creían que...\") y luego cuenta lo que dice la investigación. Sin nombres de usuario.\n")
    p = f"""Escribe el guion de un vídeo vertical CORTO, de 30 a 60 segundos (90-160 palabras de narración en total),
para el canal
de aviones y helicópteros "{CFG['canal']}". Tema: {tema['titulo']}{titulo_parte}. Categoría: {categoria}.
{serie}
{GUIA_CATEGORIA.get(categoria, '').replace("{n}", str(parte))}
{ESTRUCTURA_ELEGIDA if categoria == 'accidente' and parte == 1 and total == 1 else ''}
{INTERACCION.get((categoria, parte if total > 1 else 0), '')}{publico}
{NORMAS_AV.format(constantes=json.dumps(CFG['constantes']))}
FUENTES:
{texto[:28000]}

Devuelve JSON:
{{
 "titulo_youtube": "máx 70 caracteres, palabra clave al principio, curiosidad, termina en '{titulo_parte.strip()}' si es una serie",
 "fuente_corta": "Wikipedia / informe oficial",
 "palabras_clave": ["5-8 búsquedas reales de la gente sobre este tema"],
 "descripcion": "2 primeras líneas con la palabra clave y el gancho; luego 3-4 frases; sin URL",
 "tags": ["12-15 etiquetas"],
 "hashtags": ["5-8 hashtags de aviación concretos, con #"],
 "pregunta_comentarios": "una pregunta abierta para comentarios (no de elegir opciones), p. ej. '¿Habrías hecho lo mismo en la cabina?'",
 "titulo_post": "gancho para Instagram, 1-2 emojis, máx 80 caracteres",
 "gancho": "texto grande en pantalla, 4-9 palabras",
 "texto_post": "4-6 frases cortas con emojis como viñetas, el dato más impactante, y al final 'Guárdalo y compártelo con alguien que vuele pronto'",
 "paises": ["códigos ISO3 de los países implicados, o vacío"],
 "calculos": [{{"operacion": "35000 * 0.3048", "resultado": 10668}}],
 "aeronave": {{"modelo": "uno de: a320, b737, b757, b777, a330, a340, b747, a380, dc10, md80, rj85, atr72, c130, caza, heli_ligero, heli_medio, heli_militar, heli_tandem (el más parecido al aparato real de la historia)",
              "colores": {{"fuselaje": "#hex", "deriva": "#hex (cola)", "franja": "#hex", "motor": "#hex"}},
              "texto": "nombre de la aerolínea u operador en MAYÚSCULAS para pintarlo en el fuselaje, o CABINA ABIERTA si es un tema general"}},
 "escenario": {{"terreno": "hierba|campo|selva|mar|montana|nieve|desierto|ciudad", "hora": "dia|atardecer|noche", "tormenta": false}},
 "escenas": [
   {{"narracion": "...", "toma": "vuelo", "params": {{"camara": "lateral"}}, "tarjeta": {{"etiqueta": "AERONAVE / 01", "titulo": "Boeing 757"}}, "short": true}},
   {{"narracion": "...", "toma": "despegue", "tarjeta": {{"etiqueta": "VELOCIDAD", "titulo": "250 km/h"}}}},
   {{"narracion": "...", "toma": "emergencia", "params": {{"fuego": true}}, "etiquetas": [{{"parte": "motor", "texto": "motor 2 apagado"}}], "escenario": {{"hora": "noche", "tormenta": true}}}},
   {{"narracion": "...", "toma": "ala_flujo", "params": {{"angulo": 18, "perdida": true}}, "tarjeta": {{"etiqueta": "ALA / 02", "titulo": "Pérdida"}},
     "comparacion": [{{"titulo": "Vuelo normal", "texto": "el aire sigue el ala", "angulo": 5}}, {{"titulo": "Pérdida", "texto": "el aire se despega", "angulo": 18}}]}},
   {{"narracion": "...", "toma": "globo", "puntos": [{{"nombre": "Madrid", "lat": 40.47, "lon": -3.56}}, {{"nombre": "Lima", "lat": -12.02, "lon": -77.11}}]}},
   {{"narracion": "...", "toma": "rayos_x", "params": {{"pieza": "tren"}}, "tarjeta": {{"etiqueta": "TREN PRINCIPAL / 03", "titulo": "Freno multidisco"}}}},
   {{"narracion": "...", "toma": "pista", "cierre": true}}
 ]
}}
El vídeo es una ANIMACIÓN 3D que se genera sola a partir de estas tomas. Alterna escala y punto de vista según la narración. Si explicas un componente, muéstralo en detalle.
Vuelve al plano general para mostrar el efecto. Evita repetir la misma toma consecutiva si hay otra
que ilustre el mismo hecho. Nunca inventes una maniobra para variar el plano. Cada escena elige una "toma":
- "pista": el aparato parado en la pista y la cámara girando alrededor (presentar el avión).
- "rodaje": rodando por la pista. "despegue": carrera y despegue. "aterrizaje": aproximación y toma de tierra.
- "vuelo": en vuelo. params.camara: lateral | persecucion | frontal | abajo | arriba; params.altitud_m opcional.
- "viraje": girando inclinado. "emergencia": en apuros, picando y balanceándose (params.fuego true/false).
- "ala_flujo": primer plano del ala con las líneas de aire (params.angulo en grados, params.perdida true/false).
- "motor": primer plano del motor (params.estado: normal | apagado | fuego).
- "rayos_x": el aparato en líneas de alambre con una pieza en rojo (params.pieza: motor | tren | ala | cola | rotor | rotor_cola | cabina | fuselaje).
- "globo": la Tierra con la ruta dibujándose entre "puntos" (nombre, lat, lon de aeropuertos o ciudades; 2 a 4).
- "cenital": vista desde arriba. Helicópteros: "heli_estacionario" (quieto en el aire con el flujo del rotor), "heli_vuelo", "heli_rotor" (primer plano del rotor con el aire bajando).
"escenario" global: terreno, hora y tormenta de la historia; una escena puede cambiarlo con su propio "escenario"
(p. ej. la parte de la tormenta). Usa "atardecer" o "noche" cuando la historia ocurre así o para dar ambiente.
"tarjeta" (opcional, en unas 6-9 escenas): etiqueta corta en mayúsculas tipo "ALA / 02", "VELOCIDAD", "17:42"
y un título de 1-3 palabras o una cifra con unidad ("60 toneladas", "Sustentación"). Las cifras, de las fuentes.
"etiquetas" (opcional): 1-2 rótulos que señalan una pieza visible (parte: morro, cabina, ala, flaps, alerones,
motor, tren, cola, estabilizador, fuselaje, rotor, rotor_cola) con un texto de 1-4 palabras.
"comparacion" (opcional, solo aerodinámica): 2 casos con su perfil de ala y ángulo. NO es una pregunta al público.
Varía las tomas: no repitas la misma dos veces seguidas, y alterna planos generales y de detalle.
En accidentes: nada de víctimas; el impacto nunca se muestra, se corta antes (emergencia, humo, tormenta).
4 a 8 escenas de 1 o 2 frases cortas. Cuenta la historia COMPLETA en este único vídeo (sin partes). La primera
escena engancha en los 2 primeros segundos (un dato o una frase que obligue a seguir viendo). La última lleva
"cierre": true y es {'el gancho de la parte 2' if total > 1 and parte == 1 else 'la pregunta para comentarios'}.
"gancho": texto en pantalla para los 2 primeros segundos, de 4 a 9 palabras, que haga imposible no seguir viendo
(p. ej. "Este avión voló 20 minutos sin nadie consciente", "MITO: abrir la puerta en pleno vuelo"). Cifras, de las fuentes."""
    return bot.gemini(p)


def corregir_guion(g, error, texto):
    """En vez de reescribir todo (gasta cupo), se pide arreglar solo las cifras sin respaldo."""
    p = f"""Este guion (JSON) tiene cifras que NO aparecen en las fuentes: {error}
Corrígelo: elimina esas cifras o cámbialas por otras que SÍ estén en las fuentes, sin tocar nada
más. Si una cifra viene de una conversión de unidades, pon la operación en "calculos" usando solo
cifras de las fuentes y estas constantes: {json.dumps(CFG['constantes'])}.
Devuelve el JSON completo corregido, con la misma estructura.
GUION:
{json.dumps(g, ensure_ascii=False)}
FUENTES:
{texto[:20000]}"""
    return bot.gemini(p)


# ---------------------------------------------------------------- Visuales extra
_pintar_original = bot.pintar


def pintar_av(escena, g, destino, ancho, alto, subtitulo=None):
    v = escena.get("visual")
    if v not in ("cronologia", "fuerzas"):
        return _pintar_original(escena, g, destino, ancho, alto, subtitulo)
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import numpy as np
    from matplotlib import font_manager as fm
    import textwrap
    c = CFG["colores"]
    negra = fm.FontProperties(fname=bot.fuente_tipo("Black"))
    bold = fm.FontProperties(fname=bot.fuente_tipo("Bold"))
    vertical = alto > ancho
    esc = ancho / 1920 if not vertical else ancho / 1080
    fig = plt.figure(figsize=(ancho / 100, alto / 100), dpi=100, facecolor=c["fondo"])
    ax = fig.add_axes([0, 0, 1, 1])
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)
    ax.axis("off")
    ax.add_patch(plt.Rectangle((0, 0.965), 1, 0.035, color=c["acento"]))
    ax.text(0.03, 0.982, CFG["canal"].upper(), color="#FFFFFF", fontproperties=bold, fontsize=22 * esc, va="center")
    rot = escena.get("rotulo", "")
    ax.text(0.5, 0.86, "\n".join(textwrap.wrap(rot.upper(), 14 if vertical else 30)), color=c["texto"],
            fontproperties=negra, fontsize=(52 if vertical else 48) * esc, ha="center", va="center")
    if v == "cronologia":
        ev = escena.get("eventos", [])[:5]
        y0, paso = (0.68, 0.11) if vertical else (0.68, 0.12)
        ax.plot([0.12, 0.12], [y0 + 0.02, y0 - paso * (len(ev) - 1) - 0.02], color=c["acento"], lw=4 * esc)
        for k, e in enumerate(ev):
            y = y0 - k * paso
            ax.add_patch(plt.Circle((0.12, y), 0.012, color=c["rojo"]))
            ax.text(0.16, y, str(e.get("hora", "")), color=c["acento"], fontproperties=negra,
                    fontsize=(40 if vertical else 36) * esc, va="center")
            ax.text(0.16, y - (0.045 if vertical else 0.05), "\n".join(textwrap.wrap(str(e.get("texto", "")), 34 if vertical else 70)),
                    color=c["texto"], fontproperties=bold, fontsize=(26 if vertical else 24) * esc, va="center")
    else:  # fuerzas sobre un perfil alar NACA 2412
        bx = fig.add_axes([0.15, 0.25, 0.7, 0.45] if not vertical else [0.05, 0.35, 0.9, 0.3])
        bx.set_facecolor(c["fondo"])
        bx.axis("off")
        x = np.linspace(0, 1, 200)
        m, pp, t = 0.02, 0.4, 0.12
        yt = 5 * t * (0.2969 * np.sqrt(x) - 0.126 * x - 0.3516 * x**2 + 0.2843 * x**3 - 0.1015 * x**4)
        yc = np.where(x < pp, m / pp**2 * (2 * pp * x - x**2), m / (1 - pp)**2 * ((1 - 2 * pp) + 2 * pp * x - x**2))
        bx.fill(np.r_[x, x[::-1]], np.r_[yc + yt, (yc - yt)[::-1]], color=c["suave"])
        flechas = [((0.4, 0.08), (0, 0.32), "SUSTENTACIÓN", c["acento"]),
                   ((0.4, -0.06), (0, -0.3), "PESO", c["rojo"]),
                   ((-0.05, 0.02), (-0.3, 0), "EMPUJE", "#1E88E5"),
                   ((1.05, 0.02), (0.3, 0), "RESISTENCIA", "#E64A19")]
        for (x0, y0), (dx, dy), et, col in flechas:
            bx.annotate("", xy=(x0 + dx, y0 + dy), xytext=(x0, y0),
                        arrowprops=dict(arrowstyle="-|>", color=col, lw=5 * esc, mutation_scale=40 * esc))
            tx, ty = (x0 + dx * 1.15, y0 + dy * 1.15) if dx == 0 else (x0 + dx * 0.6, y0 + 0.09)
            bx.text(tx, ty, et, color=col, fontproperties=negra,
                    fontsize=(30 if vertical else 28) * esc, ha="center", va="center")
        bx.set_xlim(-0.5, 1.5)
        bx.set_ylim(-0.45, 0.5)
        bx.set_aspect("equal")
    ax.text(0.03, 0.025, f"Fuente: {g.get('fuente_corta', 'Wikipedia')}", color=c["suave"], fontproperties=bold, fontsize=16 * esc)
    if subtitulo:
        t = ax.text(0.5, 0.2 if vertical else 0.09, subtitulo, color="#111111", fontproperties=negra,
                    fontsize=(44 if vertical else 36) * esc, ha="center", va="center",
                    bbox=dict(boxstyle="round,pad=0.35", fc=c["acento"], ec="none"))
    fig.savefig(destino, facecolor=c["fondo"])
    plt.close(fig)


bot.pintar = pintar_av  # el montaje de bot.py usará estos visuales


def verificar_av(g, texto):
    """Comprueba también las horas y textos de la cronología (sobre una copia)."""
    import copy
    h = copy.deepcopy(g)
    if h.get("escenas") and h.get("gancho"):
        h["escenas"][0]["rotulo"] = (h["escenas"][0].get("rotulo", "") + " " + str(h["gancho"])).strip()
    for e in h["escenas"]:
        extra = []
        tj = e.get("tarjeta") or {}
        extra += [tj.get("etiqueta", ""), tj.get("titulo", "")]
        extra += [x.get("texto", "") for x in e.get("etiquetas") or []]
        extra += [f"{x.get('titulo', '')} {x.get('texto', '')}" for x in e.get("comparacion") or []]
        e["rotulo"] = (e.get("rotulo", "") + " " + " ".join(extra)).strip()
        if e.get("visual") == "cronologia":
            e["rotulo"] = e.get("rotulo", "") + " " + " ".join(
                f"{x.get('hora', '')} {x.get('texto', '')}" for x in e.get("eventos", []))
    bot.verificar(h, texto)


def hacer_historia(corto, destino):
    """Story de 15 s: el arranque del corto con un aviso arriba para ir al perfil."""
    import subprocess
    fuente = bot.fuente_tipo("Black")
    texto = "NUEVO VÍDEO - MÍRALO EN EL PERFIL"
    vf = (f"drawbox=x=0:y=120:w=iw:h=150:color=0xE8772E@0.95:t=fill,"
          f"drawtext=fontfile='{fuente}':text='{texto}':fontcolor=white:fontsize=52:"
          f"x=(w-text_w)/2:y=120+(150-text_h)/2")
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(corto), "-t", "15", "-vf", vf,
                    "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p", "-c:a", "aac",
                    "-movflags", "+faststart", str(destino)], check=True)
    return destino


# ---------------------------------------------------------------- Vídeo animado con ilustraciones IA
ESTILO = ("stylized 3D animated film still, aviation scene, soft cinematic lighting, rich but natural colors, "
          "highly detailed aircraft, depth of field, no text, no letters, no logos, no watermark")


def imagen_ia(prompt, destino, ancho, alto, semilla):
    """Ilustración con Pollinations (gratis). Sin clave: 1 imagen cada ~15 s."""
    import urllib.parse
    from PIL import Image
    url = "https://image.pollinations.ai/prompt/" + urllib.parse.quote(f"{prompt}, {ESTILO}")
    params = {"width": ancho, "height": alto, "model": "flux", "nologo": "true", "seed": semilla, "safe": "true"}
    clave = os.environ.get("POLLINATIONS_TOKEN", "").strip()
    if clave:
        params["token"] = clave
    for intento in range(4):
        try:
            r = requests.get(url, params=params, timeout=180, headers=UA)
            if r.status_code == 200 and r.headers.get("content-type", "").startswith("image"):
                destino.write_bytes(r.content)
                Image.open(destino).convert("RGB").save(destino)
                if not clave:
                    time.sleep(16)
                return True
            log("Imagen IA", r.status_code)
        except Exception as ex:
            log("Imagen IA falló:", str(ex)[:120])
        time.sleep(20 * (intento + 1))
    return False


def fondo_respaldo(ancho, alto):
    from PIL import Image, ImageDraw
    im = Image.new("RGB", (ancho, alto))
    d = ImageDraw.Draw(im)
    for y in range(alto):
        t = y / alto
        d.line([(0, y), (ancho, y)], fill=(int(205 + 45 * t), int(228 + 15 * t), int(247 - 10 * t)))
    return im


def fuente_pil(peso, tam):
    from PIL import ImageFont
    return ImageFont.truetype(bot.fuente_tipo(peso), int(tam))


def texto_con_sombra(d, xy, texto, fuente, relleno="#FFFFFF", anchor="mm"):
    x, y = xy
    for dx, dy in ((3, 3), (2, 2)):
        d.text((x + dx, y + dy), texto, font=fuente, fill=(0, 0, 0, 160), anchor=anchor)
    d.text((x, y), texto, font=fuente, fill=relleno, anchor=anchor)


def componer_base(e, g, img, ancho, alto, tmp):
    """Fotograma base de la escena (sin subtítulos)."""
    import textwrap
    from PIL import Image, ImageDraw, ImageFilter
    c = CFG["colores"]
    bg = Image.open(img).convert("RGB") if img and img.exists() else fondo_respaldo(ancho, alto)
    bg = bg.resize((ancho, alto), Image.LANCZOS)
    v = e.get("visual", "escena")
    vertical = alto > ancho
    if v in ("cifra", "cronologia", "barras", "mapa", "fuerzas"):
        # gráfico de datos en una tarjeta sobre la ilustración desenfocada
        fondo = bg.filter(ImageFilter.GaussianBlur(18))
        fondo = Image.blend(fondo, Image.new("RGB", fondo.size, (255, 255, 255)), 0.25)
        tarjeta_png = tmp.with_name(tmp.stem + "_tarjeta.png")
        pintar_av(e, g, tarjeta_png, ancho, alto)
        tarjeta = Image.open(tarjeta_png).convert("RGB")
        f = 0.86
        tw, th = int(ancho * f), int(alto * f)
        tarjeta = tarjeta.resize((tw, th), Image.LANCZOS)
        mascara = Image.new("L", (tw, th), 0)
        ImageDraw.Draw(mascara).rounded_rectangle([0, 0, tw, th], radius=int(28 * ancho / 1920), fill=255)
        sombra = Image.new("RGBA", fondo.size, (0, 0, 0, 0))
        ImageDraw.Draw(sombra).rounded_rectangle([(ancho - tw) // 2 + 8, (alto - th) // 2 + 12,
                                                  (ancho + tw) // 2 + 8, (alto + th) // 2 + 12],
                                                 radius=int(28 * ancho / 1920), fill=(0, 0, 0, 90))
        fondo = Image.alpha_composite(fondo.convert("RGBA"), sombra.filter(ImageFilter.GaussianBlur(14)))
        fondo.paste(tarjeta, ((ancho - tw) // 2, (alto - th) // 2), mascara)
        return fondo.convert("RGB")
    # escena ilustrada: imagen a pantalla completa + rótulo arriba
    lienzo = bg.convert("RGBA")
    capa = Image.new("RGBA", lienzo.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(capa)
    alto_degradado = int(alto * (0.30 if vertical else 0.34))
    for y in range(alto_degradado):
        d.line([(0, y), (ancho, y)], fill=(8, 25, 45, int(170 * (1 - y / alto_degradado))))
    lienzo = Image.alpha_composite(lienzo, capa)
    d = ImageDraw.Draw(lienzo)
    esc = ancho / (1080 if vertical else 1920)
    d.text((int(90 * esc), int(70 * esc)), CFG["canal"].upper(), font=fuente_pil("Bold", 30 * esc),
           fill=c["acento"], anchor="lm")
    rot = (e.get("rotulo") or "").upper()
    if rot:
        lineas = textwrap.wrap(rot, 16 if vertical else 30)[:3]
        tam = (78 if v == "portada" else 62) * esc
        y0 = int(alto * (0.12 if vertical else 0.13))
        for k, linea in enumerate(lineas):
            texto_con_sombra(d, (ancho // 2, y0 + int(k * tam * 1.1)), linea, fuente_pil("Black", tam))
    if v == "cierre":
        texto_con_sombra(d, (ancho // 2, int(alto * 0.62)), CFG["usuario_instagram"], fuente_pil("Black", 58 * esc),
                         relleno=c["acento"])
    return lienzo.convert("RGB")


def subtitulo_png(texto, ancho, alto, destino):
    from PIL import Image, ImageDraw
    c = CFG["colores"]
    vertical = alto > ancho
    esc = ancho / (1080 if vertical else 1920)
    im = Image.new("RGBA", (ancho, alto), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    f = fuente_pil("Black", (56 if vertical else 46) * esc)
    while d.textlength(texto, font=f) > ancho * 0.86 and f.size > 20:
        f = fuente_pil("Black", f.size * 0.92)
    w = d.textlength(texto, font=f)
    y = int(alto * (0.78 if vertical else 0.86))
    pad = int(18 * esc)
    d.rounded_rectangle([(ancho - w) / 2 - pad, y - f.size * 0.75, (ancho + w) / 2 + pad, y + f.size * 0.75],
                        radius=int(16 * esc), fill=c["acento"])
    d.text((ancho / 2, y), texto, font=f, fill="#111111", anchor="mm")
    im.save(destino)


def clip_animado(e, g, mp3, salida, ancho, alto, pref, img, idx):
    """Ilustración con movimiento de cámara + subtítulos sincronizados por palabras."""
    import subprocess
    S = bot.SALIDA
    d = bot.duracion(mp3) + 0.35
    frames = int(d * 25)
    base = S / f"{pref}_base.png"
    componer_base(e, g, img, ancho, alto, base).save(base)
    mov = e.get("movimiento") or ["acercar", "derecha", "alejar", "izquierda"][idx % 4]
    es_dato = e.get("visual") in ("cifra", "cronologia", "barras", "mapa", "fuerzas")
    zmax = 1.04 if es_dato else 1.15
    inc = (zmax - 1) / max(frames, 1)
    if mov == "alejar" and not es_dato:
        z = f"if(eq(on,0),{zmax},max(zoom-{inc:.6f},1.0))"
    else:
        z = f"min(zoom+{inc:.6f},{zmax})"
    if mov == "derecha" and not es_dato:
        x = f"(iw-iw/zoom)*on/{frames}"
    elif mov == "izquierda" and not es_dato:
        x = f"(iw-iw/zoom)*(1-on/{frames})"
    else:
        x = "iw/2-(iw/zoom/2)"
    filtro = [f"[0:v]scale={ancho * 2}:{alto * 2},zoompan=z='{z}':x='{x}':y='ih/2-(ih/zoom/2)':d={frames}:s={ancho}x{alto}:fps=25[v0]"]
    entradas = ["-i", base.name]
    partes = bot.trozos(e["narracion"])
    total = sum(len(p.split()) for p in partes) or 1
    t = 0.0
    for k, parte in enumerate(partes):
        png = S / f"{pref}_sub{k:02}.png"
        subtitulo_png(parte, ancho, alto, png)
        dur = d * len(parte.split()) / total
        entradas += ["-loop", "1", "-i", png.name]
        filtro.append(f"[v{k}][{k + 1}:v]overlay=0:0:enable='between(t,{t:.2f},{t + dur:.2f})'[v{k + 1}]")
        t += dur
    entradas += ["-i", mp3.name]
    n_audio = len(partes) + 1
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *entradas, "-filter_complex", ";".join(filtro),
                    "-map", f"[v{len(partes)}]", "-map", f"{n_audio}:a", "-t", f"{d:.2f}",
                    "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p", "-c:a", "aac",
                    "-ar", "44100", "-b:a", "160k", "-af", "apad", salida.name], check=True, cwd=S)
    return d


def montar_animado(g):
    import random
    S = bot.SALIDA
    S.mkdir(exist_ok=True)
    semilla = random.randint(1, 10_000_000)
    horiz, vert, capitulos, t = [], [], [], 0.0
    for i, e in enumerate(g["escenas"]):
        prompt = e.get("imagen") or "airliner flying above the clouds at sunset"
        img_h = S / f"ia_h{i:02}.jpg"
        if not imagen_ia(prompt, img_h, 1344, 768, semilla + i):
            img_h = None
        mp3 = S / f"v{i:02}.mp3"
        bot.voz(e["narracion"], "A", mp3)
        h = S / f"h{i:02}.mp4"
        d = clip_animado(e, g, mp3, h, 1920, 1080, f"h{i:02}", img_h, i)
        horiz.append(h)
        capitulos.append((t, e.get("rotulo") or e.get("visual", "")))
        t += d
        if e.get("short") or e.get("visual") == "cierre":
            img_v = S / f"ia_v{i:02}.jpg"
            if not imagen_ia(prompt, img_v, 768, 1344, semilla + i):
                img_v = None
            s = S / f"s{i:02}.mp4"
            clip_animado(e, g, mp3, s, 1080, 1920, f"s{i:02}", img_v, i)
            vert.append(s)
    largo, corto = S / "video.mp4", S / "corto.mp4"
    bot.unir(horiz, largo)
    bot.unir(vert, corto)
    # miniatura: la portada ilustrada
    from PIL import Image
    Image.open(S / "h00_base.png").resize((1280, 720)).save(S / "miniatura.png")
    log(f"Vídeo {bot.duracion(largo):.0f}s, corto {bot.duracion(corto):.0f}s")
    g["_capitulos"] = bot.capitulos_youtube(capitulos)
    return largo, corto


# ---------------------------------------------------------------- Animación 3D
FPS = 24
RESOLUCION = {"h": (1280, 720), "v": (720, 1280)}
TOMAS_VALIDAS = {"pista", "rodaje", "despegue", "aterrizaje", "vuelo", "viraje", "emergencia", "ala_flujo", "motor",
                 "globo", "heli_estacionario", "heli_vuelo", "heli_rotor", "cenital", "rayos_x"}


def preparar_tareas(g, semilla_base):
    """Voz con tiempos por palabra para cada escena y lista de tomas 3D a renderizar."""
    import math
    S = bot.SALIDA
    S.mkdir(exist_ok=True)
    tareas = []
    aer = g.get("aeronave") or {"modelo": "a320"}
    for i, e in enumerate(g["escenas"]):
        mp3 = S / f"v{i:02}.mp3"
        e["_palabras"] = bot.voz_palabras(e["narracion"], mp3, (g.get("_plantilla") or {}).get("voz"))
        d = bot.duracion(mp3)
        e["_frames"] = int(math.ceil((d + 0.45) * FPS))
    esc = g["escenas"]
    esc[-1]["cierre"] = True
    # la portada (primer fotograma) tiene que ser el avión o helicóptero, nunca el globo ni un diagrama
    sin_aparato = {"globo", "rayos_x", "ala_flujo"}
    if g.get("_categoria") != "especial" and (esc[0].get("toma") in sin_aparato or esc[0].get("toma") not in TOMAS_VALIDAS):
        heli = (g.get("aeronave") or {}).get("modelo", "").startswith("heli")
        esc[0]["toma"] = "heli_vuelo" if heli else ("emergencia" if g.get("_categoria") == "accidente" else "vuelo")
        esc[0]["params"] = {"camara": "lateral", "fuego": False}
        esc[0].pop("puntos", None)
    log(f"Vídeo de {sum(e['_frames'] for e in esc) / FPS:.0f} s")
    import random
    rnd = random.Random(semilla_base)
    sol = rnd.randint(40, 320)  # cada vídeo con la luz desde otro ángulo
    usadas = []
    camaras = ["lateral", "persecucion", "frontal", "abajo", "arriba"]
    for i, e in enumerate(esc):
        toma = e.get("toma") if e.get("toma") in TOMAS_VALIDAS else "vuelo"
        if g.get("_categoria") == "accidente" and toma == "ala_flujo" and not (e.get("params") or {}).get("perdida"):
            toma = "emergencia" if i > len(esc) // 2 else "vuelo"
        if toma in ("vuelo", "viraje", "emergencia"):
            params = dict(e.get("params") or {})
            disponibles = [c for c in camaras if c not in usadas[-3:]]
            if params.get("camara") not in disponibles or not usadas:
                params["camara"] = rnd.choice(disponibles)
            usadas.append(params["camara"])
            e["params"] = params
        escv = {"sol": sol}
        escv.update(g.get("escenario") or {})
        escv.update(e.get("escenario") or {})
        params = dict(e.get("params") or {})
        if toma == "globo":
            params["puntos"] = [p for p in (e.get("puntos") or []) if "lat" in p and "lon" in p]
        for o in ["v"]:  # un solo vídeo vertical: el mismo para Instagram y YouTube
            ancho, alto = RESOLUCION[o]
            tareas.append({"id": f"e{i:02}{o}", "toma": toma, "params": params, "aeronave": aer, "escenario": escv,
                           "frames": e["_frames"], "fps": FPS, "ancho": ancho, "alto": alto, "muestras": 8,
                           "semilla": (semilla_base + i * 7) % 100000})
    (S / "tareas.json").write_text(json.dumps(tareas, ensure_ascii=False), encoding="utf-8")
    log(f"{len(tareas)} tomas 3D, {sum(t['frames'] for t in tareas)} fotogramas")
    return tareas


def montar_3d(g, dir_frames):
    import montaje3d
    S = bot.SALIDA
    def lista(orient):
        res = []
        for i, e in enumerate(g["escenas"]):
            res.append({"gancho": g.get("gancho") if i == 0 else None,
                        "tarea_id": f"e{i:02}{orient}", "frames": e["_frames"], "audio": S / f"v{i:02}.mp3",
                        "palabras": e.get("_palabras"), "tarjeta": e.get("tarjeta"), "etiquetas": e.get("etiquetas"),
                        "tormenta": bool(((g.get("escenario") or {}) | (e.get("escenario") or {})).get("tormenta")),
                        "puntos": e.get("puntos") if e.get("toma") == "globo" else None,
                        "comparacion": e.get("comparacion"), "cierre": bool(e.get("cierre"))})
        return res
    import shutil
    largo, corto = S / "video.mp4", S / "corto.mp4"
    import random
    estilo = random.choice(list(montaje3d.ESTILOS_COLOR))
    pl = g.get("_plantilla")
    log("Plantilla del vídeo:", (pl or {}).get("nombre", "estilo " + estilo))
    montaje3d.montar(lista("v"), "v", dir_frames, corto, CFG, S / "tmp_montaje", FPS, estilo=estilo, plantilla=pl)
    shutil.copy(corto, largo)  # el mismo vídeo para YouTube e Instagram
    montaje3d.miniatura(corto, g.get("titulo_youtube", ""), S / "miniatura.png", CFG["colores"]["acento"])
    capitulos, t = [], 0.0
    for e in g["escenas"]:
        nombre = (e.get("tarjeta") or {}).get("titulo") or e.get("toma", "")
        capitulos.append((t, nombre))
        t += e["_frames"] / FPS
    g["_capitulos"] = bot.capitulos_youtube(capitulos)
    log(f"Vídeo {bot.duracion(largo):.0f}s, corto {bot.duracion(corto):.0f}s")
    return largo, corto


# ---------------------------------------------------------------- Principal
MIN_ESCENAS, MIN_PALABRAS, MAX_PALABRAS = 4, 80, 175


def normalizar_guion(g):
    """La IA a veces devuelve el JSON con otra forma (escenas como texto, todo dentro de otra clave...).
    Se arregla aquí para que el resto del bot reciba siempre lo mismo."""
    if isinstance(g, list):
        g = {"escenas": g}
    if not isinstance(g, dict):
        raise ValueError("La IA no devolvió un guion válido")
    if "escenas" not in g:
        for v in g.values():
            if isinstance(v, dict) and "escenas" in v:
                g = {**g, **v}
                break
    escenas = []
    for e in g.get("escenas") or []:
        if isinstance(e, str) and e.strip():
            escenas.append({"narracion": e.strip(), "toma": "vuelo"})
        elif isinstance(e, dict):
            texto = e.get("narracion") or e.get("texto") or e.get("narration") or ""
            if isinstance(texto, list):
                texto = " ".join(map(str, texto))
            if str(texto).strip():
                e["narracion"] = str(texto).strip()
                if not isinstance(e.get("tarjeta"), dict):
                    e.pop("tarjeta", None)
                if not isinstance(e.get("etiquetas"), list):
                    e.pop("etiquetas", None)
                else:
                    e["etiquetas"] = [x for x in e["etiquetas"] if isinstance(x, dict)]
                if not isinstance(e.get("params"), dict):
                    e.pop("params", None)
                escenas.append(e)
    g["escenas"] = escenas
    for k in ("titulo_youtube", "titulo_post", "texto_post", "descripcion", "pregunta_comentarios", "gancho"):
        if not isinstance(g.get(k), str):
            g[k] = " ".join(map(str, g[k])) if isinstance(g.get(k), list) else str(g.get(k) or "")
    if not g["titulo_youtube"]:
        g["titulo_youtube"] = g["titulo_post"] or "Cabina Abierta"
    if not g["titulo_post"]:
        g["titulo_post"] = g["titulo_youtube"]
    for k in ("hashtags", "tags", "palabras_clave", "calculos"):
        if not isinstance(g.get(k), list):
            g[k] = []
    if not isinstance(g.get("aeronave"), dict):
        g["aeronave"] = {"modelo": "a320"}
    if not isinstance(g.get("escenario"), dict):
        g["escenario"] = {}
    return g


def palabras_guion(g):
    return sum(len((e.get("narracion") or "").split()) for e in g.get("escenas", []))


def longitud_ok(g):
    return len(g.get("escenas", [])) >= MIN_ESCENAS and MIN_PALABRAS <= palabras_guion(g) <= MAX_PALABRAS


def ampliar_guion(g, texto):
    """Si el guion ha salido corto (o la IA lo ha recortado), se pide completarlo."""
    largo = palabras_guion(g) > MAX_PALABRAS
    p = f"""Este guion (JSON) es DEMASIADO {'LARGO' if largo else 'CORTO'}: tiene {len(g.get('escenas', []))} escenas y {palabras_guion(g)} palabras.
Tiene que durar entre 30 y 60 segundos: entre 90 y 160 palabras de narración en total, en 4 a 8 escenas.
{'Acórtalo quitando lo menos importante' if largo else 'Amplíalo contando la historia completa y con más detalle'}, usando SOLO datos de las FUENTES.
Mantén el mismo formato JSON y todos los campos (aeronave, escenario, tomas variadas, tarjetas, la última con
"cierre": true). No anuncies vídeos futuros ni días concretos.
GUION:
{json.dumps(g, ensure_ascii=False)}
FUENTES:
{texto[:24000]}
Devuelve el JSON completo."""
    return normalizar_guion(bot.gemini(p))


def recortar_o_aceptar(g):
    """Último recurso antes de no publicar: si es largo se quitan escenas del final (manteniendo el cierre);
    si es algo corto pero tiene contenido, se acepta (mejor un vídeo de 40 s que ninguno)."""
    esc = g["escenas"]
    while palabras_guion(g) > MAX_PALABRAS and len(esc) > MIN_ESCENAS:
        esc.pop(-2 if len(esc) > 1 else -1)
    if esc:
        esc[-1]["cierre"] = True
    if palabras_guion(g) >= 60 and len(esc) >= 3:
        log(f"Guion aceptado con {palabras_guion(g)} palabras y {len(esc)} escenas")
        return g
    raise RuntimeError(f"No publico: guion demasiado corto ({palabras_guion(g)} palabras)")


def asegurar_longitud(g, texto, previo=None):
    for _ in range(2):
        if longitud_ok(g):
            return g
        log(f"Guion fuera de medida ({len(g.get('escenas', []))} escenas, {palabras_guion(g)} palabras): lo ajusto")
        try:
            g = ampliar_guion(g, texto)
        except Exception as ex:
            log("No se pudo ampliar:", ex)
    if longitud_ok(g):
        return g
    if previo is not None and longitud_ok(previo):
        return previo
    return recortar_o_aceptar(g)

def quitar_cifras(g, error):
    """Elimina las frases, tarjetas y rótulos que contienen las cifras que no se han podido verificar."""
    import re
    malas = re.findall(r"'([^']+)'", error.split(":", 1)[-1])
    if not malas:
        raise RuntimeError(f"No publico: {error}")
    tiene = lambda txt: any(m in (txt or "") for m in malas)
    def limpiar(txt):
        frases = re.split(r"(?<=[.!?…])\s+", txt or "")
        return " ".join(f for f in frases if not tiene(f)).strip()
    for e in g["escenas"]:
        e["narracion"] = limpiar(e.get("narracion", ""))
        if tiene((e.get("tarjeta") or {}).get("titulo")) or tiene((e.get("tarjeta") or {}).get("etiqueta")):
            e.pop("tarjeta", None)
        e["etiquetas"] = [x for x in e.get("etiquetas") or [] if not tiene(x.get("texto"))]
        e["comparacion"] = [x for x in e.get("comparacion") or [] if not tiene(x.get("titulo")) and not tiene(x.get("texto"))] or None
        if tiene(e.get("rotulo")):
            e["rotulo"] = ""
    g["escenas"] = [e for e in g["escenas"] if e["narracion"]]
    g["escenas"][-1]["cierre"] = True
    for k in ("descripcion", "texto_post"):
        g[k] = limpiar(g.get(k, ""))
    for k in ("titulo_youtube", "titulo_post"):
        if tiene(g.get(k)):
            for m in malas:
                g[k] = g[k].replace(m, "").replace("  ", " ").strip()
    log(f"Quitadas las frases con cifras sin respaldo: {malas}")
    if palabras_guion(g) < 60:
        raise RuntimeError(f"No publico: sin esas cifras el guion queda demasiado corto ({error})")
    return g


def video_especial():
    """Vídeo especial programado a mano (especial.json): solo el día y turno indicados."""
    ruta = bot.RAIZ / "especial.json"
    if not ruta.exists():
        return None
    esp = json.loads(ruta.read_text(encoding="utf-8"))
    if esp.get("fecha") == dt.date.today().isoformat() and esp.get("turno", turno()) == turno():
        return esp
    return None


VOCES = ["es-MX-JorgeNeural", "es-ES-AlvaroNeural", "es-US-AlonsoNeural"]


def elegir_plantilla(estado):
    """Cada vídeo con un aspecto distinto: subtítulos, marco, tarjetas, color, sonido y voz.
    Nunca repite la plantilla ni la voz del vídeo anterior."""
    import random
    import montaje3d
    previa = estado.get("ultima_plantilla") or {}
    nombres = [n for n in montaje3d.PLANTILLAS if n != previa.get("nombre")]
    nombre = random.choice(nombres)
    voces = [v for v in (CFG.get("voces") or VOCES) if v != previa.get("voz")] or VOCES
    pl = dict(montaje3d.PLANTILLAS[nombre], nombre=nombre, voz=random.choice(voces))
    estado["ultima_plantilla"] = {"nombre": nombre, "voz": pl["voz"]}
    log(f"Plantilla del vídeo: {nombre} · voz {pl['voz']}")
    return pl


# ---------------------------------------------------------------- Serie por capítulos
def leer_serie():
    if SERIE_RUTA.exists():
        return json.loads(SERIE_RUTA.read_text(encoding="utf-8"))
    return None


def generar_temporada(estado):
    """Cuando acaba una serie, Gemini prepara la siguiente (20 capítulos) sobre el accidente más pedido
    o el siguiente de la lista. Si algo falla, no pasa nada: ese día sale un vídeo normal."""
    hechas = estado.get("series_hechas", [])
    pedidos = estado.get("pedidos", {})
    candidatos = [t for t in TEMAS.get("accidente", []) if t["id"] not in hechas]
    candidatos += [t for t in TEMAS.get("accidente_nuevo", []) if t["id"] not in hechas]
    preferidos = CFG.get("series_candidatas", [])
    candidatos.sort(key=lambda t: (-pedidos.get(t["id"], 0), preferidos.index(t["id"]) if t["id"] in preferidos else 99))
    if not candidatos:
        return None
    tema = candidatos[0]
    texto, _ = reunir_fuentes(tema["fuentes"])
    if len(texto) < 6000:
        estado.setdefault("series_hechas", []).append(tema["id"])
        return None
    p = f"""Diseña una SERIE de 20 capítulos (un vídeo vertical de 40-60 s por capítulo) para el canal de aviación
"{CFG['canal']}" sobre: {tema['titulo']}. El narrador es un personaje FICTICIO (un investigador, un controlador o
un mecánico inventado, con nombre y apellido corrientes) que lo cuenta en primera persona. Los hechos salen SOLO
de las FUENTES. Respeto total a las víctimas: nada escabroso; ningún capítulo centrado en el momento de las muertes.
Sin política. Cada capítulo cuenta una sola cosa y termina en suspense. Los últimos capítulos: investigación,
causas oficiales y qué cambió en la aviación. El capítulo 20 pide en comentarios el accidente de la próxima serie.
FUENTES:
{texto[:24000]}
Devuelve JSON: {{"nombre": "nombre corto de la serie, máx 40 caracteres", "protagonista": "quién es el narrador ficticio, una frase",
"aeronave": {{"modelo": "uno de: a320, b737, b757, b777, a330, a340, b747, a380, dc10, md80, rj85, atr72, c130, heli_medio, heli_militar"}},
"capitulos": [{{"titulo": "...", "resumen": "qué hechos cuenta, 1-3 frases", "final": "frase final de suspense"}}]}}"""
    try:
        r = bot.gemini(p)
        caps = [c for c in (r.get("capitulos") or []) if isinstance(c, dict) and c.get("titulo") and c.get("resumen")]
        if len(caps) < 12:
            raise ValueError("pocos capítulos")
        serie = {"id": tema["id"], "nombre": str(r.get("nombre") or tema["titulo"])[:40],
                 "protagonista": str(r.get("protagonista") or "un investigador de accidentes ficticio"),
                 "aviso": "Serie basada en hechos reales. El narrador es un personaje ficticio; los hechos son los de la investigación oficial.",
                 "fuentes": tema["fuentes"], "aeronave": r.get("aeronave") or {}, "capitulos": caps[:20]}
    except Exception as ex:
        log("No se pudo preparar la nueva serie:", ex)
        return None
    estado["serie_datos"] = serie  # se guarda en el estado (que sí se conserva entre ejecuciones)
    estado["serie"] = {"id": serie["id"], "capitulo": 1}
    if tema["id"] not in estado.get("usados", []):
        estado.setdefault("usados", []).append(tema["id"])
    log("Nueva serie preparada:", serie["nombre"])
    return serie


def capitulo_de_hoy(estado):
    """(serie, número) si en este turno toca capítulo de la serie; si no, None."""
    if turno() != CFG.get("turno_serie", "noche"):
        return None
    serie = estado.get("serie_datos") or leer_serie()
    if serie and serie["id"] in estado.get("series_hechas", []):
        serie = None
    est = estado.get("serie") or {}
    if serie and est.get("id") != serie["id"]:
        est = estado["serie"] = {"id": serie["id"], "capitulo": 1}
    if not serie or est.get("capitulo", 1) > len(serie["capitulos"]):
        if serie and serie["id"] not in estado.get("series_hechas", []):
            estado.setdefault("series_hechas", []).append(serie["id"])
        estado.pop("serie_datos", None)
        serie = generar_temporada(estado)
        if not serie:
            return None
        est = estado["serie"]
    return serie, est.get("capitulo", 1)


def fase_guion():
    """Elige tema, escribe y verifica el guion, genera las voces y la lista de tomas 3D."""
    estado = leer_estado()
    if turno() == "tarde" and not video_especial():
        for cat, lista in estado.get("temas_extra", {}).items():
            conocidos = {t["id"] for t in TEMAS.get(cat, [])}
            TEMAS.setdefault(cat, []).extend(t for t in lista if t["id"] not in conocidos)
        try:
            actualizar_metricas(estado)
        except Exception as ex:
            log("Métricas no disponibles:", ex)
        return fase_guion_carrusel(estado)
    esp = video_especial()
    if esp:
        log("Hoy toca el vídeo especial:", esp["id"])
        g = normalizar_guion(esp["guion"])
        g["_categoria"] = "especial"
        bot.SALIDA.mkdir(exist_ok=True)
        (bot.SALIDA / "guion.json").write_text(json.dumps(g, ensure_ascii=False, indent=2), encoding="utf-8")
        preparar_tareas(g, 777)
        tema = {"id": esp["id"], "titulo": g["titulo_youtube"]}
        plan = {"g": g, "categoria": "especial", "tema": tema, "parte": 1, "total": 1, "urls": [], "estado": estado,
                "especial": True}
        (bot.SALIDA / "plan.json").write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
        log("Guion especial y voces listos")
        return
    for cat, lista in estado.get("temas_extra", {}).items():
        conocidos = {t["id"] for t in TEMAS.get(cat, [])}
        TEMAS.setdefault(cat, []).extend(t for t in lista if t["id"] not in conocidos)
    actualizar_metricas(estado)
    try:
        registrar_peticiones(estado)
    except Exception as ex:
        log("No se pudieron registrar peticiones:", ex)
    hoy = None
    try:
        hoy = capitulo_de_hoy(estado)
    except Exception as ex:
        log("Serie no disponible hoy:", ex)
    for _ in range(4):  # si un tema no tiene fuentes suficientes, se salta y se elige otro
        if hoy:
            serie, n = hoy
            caps = serie["capitulos"]
            categoria, parte, total = "serie", n, len(caps)
            tema = {"id": f"{serie['id']}-cap{n:02}", "titulo": f"{serie['nombre']}, capítulo {n}: {caps[n - 1]['titulo']}",
                    "serie": serie["nombre"], "protagonista": serie["protagonista"], "capitulo": caps[n - 1],
                    "anterior": caps[n - 2]["resumen"] if n > 1 else "", "fuentes": serie["fuentes"],
                    "aviso": serie.get("aviso", "")}
            texto, urls = reunir_fuentes(serie["fuentes"])
            log(f"Turno {turno()} · SERIE {serie['nombre']} · capítulo {n}/{total}")
            if len(texto) >= 1500:
                break
            log("Fuentes insuficientes para la serie: hoy vídeo normal")
            hoy = None
            continue
        categoria, tema, parte, total = elegir(estado)
        log(f"Turno {turno()} · {categoria} · {tema['titulo']} · parte {parte}/{total}")
        refs = tema["partes_fuentes"][parte - 1] if "partes_fuentes" in tema else tema["fuentes"]
        texto, urls = reunir_fuentes(refs)
        if len(texto) >= 1500:
            break
        log(f"Fuentes insuficientes para {tema['id']}: lo salto")
        estado.setdefault("usados", []).append(tema["id"])
        estado["pendiente"] = None
    else:
        raise RuntimeError("No hay fuentes suficientes en varios temas seguidos")
    ultimo = None
    comentarios = []
    if categoria == "serie" and (estado.get("serie") or {}).get("ig_ultimo"):
        try:
            comentarios = leer_comentarios(estado["serie"]["ig_ultimo"])
            log(f"{len(comentarios)} comentarios del capítulo anterior para el guion")
        except Exception as ex:
            log("No se pudieron leer los comentarios del capítulo anterior:", ex)
    elif parte > 1 and (estado.get("pendiente") or {}).get("ig_parte1"):
        comentarios = leer_comentarios(estado["pendiente"]["ig_parte1"])
        log(f"{len(comentarios)} comentarios de la parte 1 para el guion")
    g = normalizar_guion(escribir_guion(categoria, tema, parte, total, texto, urls, comentarios))
    g = asegurar_longitud(g, texto)
    for intento in range(3):
        for e in g["escenas"]:
            e["locutor"] = "A"  # siempre voz masculina
        try:
            verificar_av(g, texto)
            break
        except ValueError as ex:
            ultimo = ex
            log("Verificación fallida, corrigiendo solo esas cifras:", ex)
            if intento < 2 and bot.tiempo_agotado():
                log("Sin tiempo para más correcciones: quito las frases con esas cifras")
                g = quitar_cifras(g, str(ex))
                verificar_av(g, texto)
                break
            if intento < 2:
                anterior = g
                g = normalizar_guion(corregir_guion(g, str(ex), texto))
                # a veces la corrección devuelve el guion recortado: se recupera la longitud
                g = asegurar_longitud(g, texto, anterior)
                if palabras_guion(g) < palabras_guion(anterior) * 0.8:
                    log("La corrección recortó el guion; se vuelve a intentar sobre el anterior")
                    g = anterior
    else:
        # último recurso: quitar las frases con cifras sin respaldo en vez de no publicar
        g = quitar_cifras(g, str(ultimo))
        verificar_av(g, texto)
    if not longitud_ok(g):
        g = recortar_o_aceptar(g)
    bot.SALIDA.mkdir(exist_ok=True)
    (bot.SALIDA / "guion.json").write_text(json.dumps(g, ensure_ascii=False, indent=2), encoding="utf-8")
    g["_categoria"] = categoria
    if categoria == "serie":
        # la serie siempre con el mismo aspecto y la misma voz: así se reconoce al momento en el feed
        import montaje3d
        g["_plantilla"] = dict(montaje3d.PLANTILLAS["archivo"], nombre="archivo", voz=CFG.get("voz_serie", "es-ES-AlvaroNeural"))
        gancho = re.sub(r"^\s*CAP(ÍTULO|ITULO|\.)?\s*\d+\s*[:.\-]?\s*", "", g.get("gancho") or "", flags=re.I)
        g["gancho"] = f"CAP. {parte}/{total}: {gancho or tema['capitulo']['titulo']}"
    else:
        g["_plantilla"] = elegir_plantilla(estado)
    preparar_tareas(g, abs(hash(tema["id"])) + parte * 1000)
    plan = {"g": g, "categoria": categoria, "tema": tema, "parte": parte, "total": total, "urls": urls, "estado": estado}
    (bot.SALIDA / "plan.json").write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
    log("Guion y voces listos")


# ---------------------------------------------------------------- Carrusel de fotos
def escribir_carrusel(categoria, tema, texto):
    p = f"""Crea un CARRUSEL de Instagram (7 diapositivas de foto + texto) para el canal de aviación "{CFG['canal']}".
Tema: {tema['titulo']}. Categoría: {categoria}.
{NORMAS_AV.format(constantes=json.dumps(CFG['constantes']))}
FUENTES:
{texto[:20000]}

Devuelve JSON:
{{
 "titulo_post": "gancho para Instagram, 1-2 emojis, máx 80 caracteres",
 "texto_post": "3-5 frases cortas con emojis como viñetas y al final 'Guárdalo para tenerlo a mano'",
 "pregunta_comentarios": "pregunta abierta para comentarios (sin opciones)",
 "hashtags": ["5-8 hashtags de aviación"],
 "calculos": [],
 "aeronave": {{"modelo": "uno de: a320, b737, b757, b777, a330, a340, b747, a380, dc10, md80, rj85, atr72, c130, caza, heli_ligero, heli_medio, heli_militar, heli_tandem", "colores": {{"deriva": "#hex"}}, "texto": "nombre del operador en MAYÚSCULAS o CABINA ABIERTA"}},
 "escenario": {{"terreno": "hierba|campo|selva|mar|montana|nieve|desierto|ciudad", "hora": "dia|atardecer|noche", "tormenta": false}},
 "diapositivas": [
   {{"titulo": "PORTADA: frase gancho de 4-9 palabras", "toma": "vuelo", "params": {{"camara": "frontal"}}}},
   {{"etiqueta": "DATO 1", "titulo": "título corto (máx 6 palabras)", "texto": "explicación de máx 30 palabras", "toma": "rayos_x", "params": {{"pieza": "motor"}}}},
   {{"etiqueta": "...", "titulo": "...", "texto": "...", "toma": "pista"}},
   {{"titulo": "CIERRE: una frase final que invite a comentar", "texto": "...", "toma": "viraje"}}
 ]
}}
Exactamente 7 diapositivas: portada, 5 de contenido (un dato o paso por diapositiva, que se entienda sin vídeo) y cierre.
Cada una con una "toma" de: pista, despegue, aterrizaje, vuelo, viraje, emergencia, motor, rayos_x, cenital, ala_flujo,
heli_estacionario, heli_vuelo, heli_rotor (helicópteros), con "params" si hace falta (camara, pieza, estado, angulo).
Varía las tomas. En la portada, siempre el avión o helicóptero (nunca globo ni diagrama).
{GUIA_CATEGORIA.get(categoria, '')}"""
    g = bot.gemini(p)
    if not isinstance(g, dict):
        raise ValueError("La IA no devolvió un carrusel válido")
    diapos = [d for d in (g.get("diapositivas") or []) if isinstance(d, dict) and (d.get("titulo") or d.get("texto"))]
    if len(diapos) < 4:
        raise ValueError(f"Carrusel con solo {len(diapos)} diapositivas")
    g["diapositivas"] = diapos[:10]
    for k in ("titulo_post", "texto_post", "pregunta_comentarios"):
        g[k] = str(g.get(k) or "")
    for k in ("hashtags", "calculos"):
        g[k] = g.get(k) if isinstance(g.get(k), list) else []
    if not isinstance(g.get("aeronave"), dict):
        g["aeronave"] = {"modelo": "a320"}
    if not isinstance(g.get("escenario"), dict):
        g["escenario"] = {}
    return g


def verificar_carrusel(g, texto):
    pseudo = {"titulo_youtube": "", "titulo_post": g["titulo_post"], "texto_post": g["texto_post"], "descripcion": "",
              "calculos": g.get("calculos", []),
              "escenas": [{"narracion": f"{d.get('titulo', '')}. {d.get('texto', '')}", "rotulo": d.get("etiqueta", "")}
                          for d in g["diapositivas"]]}
    bot.verificar(pseudo, texto)


def carrusel_sin_cifras(g, error):
    """Quita las diapositivas (de contenido) con cifras que no se han podido verificar."""
    import re
    malas = re.findall(r"'([^']+)'", error.split(":", 1)[-1])
    tiene = lambda txt: any(m in (txt or "") for m in malas)
    d = g["diapositivas"]
    g["diapositivas"] = [x for k, x in enumerate(d) if k in (0, len(d) - 1) or not
                         (tiene(x.get("titulo")) or tiene(x.get("texto")) or tiene(x.get("etiqueta")))]
    for x in (g["diapositivas"][0], g["diapositivas"][-1]):
        for k in ("titulo", "texto", "etiqueta"):
            if tiene(x.get(k)):
                x[k] = ""
    g["texto_post"] = " ".join(f for f in re.split(r"(?<=[.!?…])\s+", g["texto_post"]) if not tiene(f))
    if tiene(g["titulo_post"]):
        g["titulo_post"] = "✈️ " + CFG["canal"]
    return g


def fase_guion_carrusel(estado):
    for _ in range(4):
        categoria, tema, _, _ = elegir(estado, formato="carrusel")
        log(f"Carrusel · {categoria} · {tema['titulo']}")
        texto, urls = reunir_fuentes(tema.get("fuentes") or [])
        if len(texto) >= 1200:
            break
        log(f"Fuentes insuficientes para {tema['id']}: lo salto")
        estado.setdefault("usados", []).append(tema["id"])
    else:
        raise RuntimeError("No hay fuentes suficientes en varios temas seguidos")
    g = escribir_carrusel(categoria, tema, texto)
    try:
        verificar_carrusel(g, texto)
    except ValueError as ex:
        log("Carrusel: quito las diapositivas con cifras sin respaldo:", ex)
        g = carrusel_sin_cifras(g, str(ex))
        verificar_carrusel(g, texto)
    if len(g["diapositivas"]) < 3:
        raise RuntimeError("No publico: el carrusel se ha quedado sin contenido verificable")
    S = bot.SALIDA
    S.mkdir(exist_ok=True)
    tareas = []
    import random
    rnd = random.Random(abs(hash(tema["id"])))
    for i, d in enumerate(g["diapositivas"]):
        toma = d.get("toma") if d.get("toma") in TOMAS_VALIDAS else "vuelo"
        if i == 0 and toma in ("globo", "rayos_x", "ala_flujo"):
            toma = "vuelo"
        params = dict(d.get("params") or {}) if isinstance(d.get("params"), dict) else {}
        esc = {"sol": rnd.randint(40, 320)}
        esc.update(g.get("escenario") or {})
        tareas.append({"id": f"s{i:02}c", "toma": toma, "params": params, "aeronave": g["aeronave"], "escenario": esc,
                       "frames": 1, "fps": FPS, "ancho": 1080, "alto": 1350, "muestras": 24,
                       "semilla": rnd.randint(1, 99999)})
    (S / "tareas.json").write_text(json.dumps(tareas, ensure_ascii=False), encoding="utf-8")
    (S / "guion.json").write_text(json.dumps(g, ensure_ascii=False, indent=2), encoding="utf-8")
    plan = {"formato": "carrusel", "g": g, "categoria": categoria, "tema": tema, "parte": 1, "total": 1,
            "urls": urls, "estado": estado}
    (S / "plan.json").write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
    log(f"Carrusel listo: {len(tareas)} diapositivas")


def publicar_carrusel(plan, dir_frames):
    import subprocess, montaje3d
    g, categoria, tema, urls, estado = (plan[k] for k in ("g", "categoria", "tema", "urls", "estado"))
    S = bot.SALIDA
    imagenes = []
    n = len(g["diapositivas"])
    for i, d in enumerate(g["diapositivas"]):
        seg = sorted(Path(dir_frames).glob(f"seg_s{i:02}c_*.mp4"))
        base = S / f"base_s{i:02}.jpg"
        if seg:
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(seg[0]), "-frames:v", "1", "-q:v", "2",
                            str(base)], check=True)
        else:
            raise RuntimeError(f"Falta el render de la diapositiva {i}")
        imagenes.append(montaje3d.componer_slide(base, d, i, n, CFG, S / f"diapo_{i + 1:02}.jpg"))
    if PRUEBA:
        log("Modo prueba: carrusel creado, no se sube.")
        return
    tags_h = " ".join(g.get("hashtags", [])[:8])
    caption = (f"{g['titulo_post']}\n\n{g['texto_post']}\n\n💬 {g.get('pregunta_comentarios', '')}\n\n"
               f"🎬 Imágenes recreadas en 3D\n\n{tags_h} {CFG['hashtags']}")
    etiqueta = f"{dt.date.today():%Y%m%d}-{turno()}-carrusel-{int(time.time())}"
    url0 = bot.url_publica(imagenes, etiqueta)
    base_url = url0.rsplit("/", 1)[0]
    media_id = bot.subir_carrusel([f"{base_url}/{p.name}" for p in imagenes], caption) if os.environ.get("IG_TOKEN") else None
    if media_id:
        estado.setdefault("publicados", []).append({"id": media_id, "categoria": f"carrusel_{categoria}", "tema": tema["id"],
                                                     "fecha": dt.datetime.utcnow().isoformat()})
        estado["publicados"] = estado["publicados"][-200:]
    estado.setdefault("usados", []).append(tema["id"])
    guardar_estado(estado)
    log("Hecho (carrusel)")


def fase_render(worker=0, total=1):
    import subprocess
    subprocess.run([sys.executable, str(bot.RAIZ / "render3d.py"), str(bot.SALIDA / "tareas.json"),
                    str(bot.SALIDA / "fotogramas"), "--worker", str(worker), "--total", str(total)], check=True)


def fase_publicar(dir_frames=None):
    plan = json.loads((bot.SALIDA / "plan.json").read_text(encoding="utf-8"))
    if plan.get("formato") == "carrusel":
        return publicar_carrusel(plan, dir_frames or str(bot.SALIDA / "fotogramas"))
    g, categoria, tema, parte, total, urls, estado = (plan[k] for k in ("g", "categoria", "tema", "parte", "total", "urls", "estado"))
    especial = plan.get("especial", False)
    largo, corto = montar_3d(g, dir_frames or str(bot.SALIDA / "fotogramas"))
    if PRUEBA:
        log("Modo prueba: no se sube nada.")
        return
    tags_h = " ".join(g.get("hashtags", [])[:8])
    pregunta = g.get("pregunta_comentarios", "")
    fuentes_txt = "\n".join(urls)
    es_serie = categoria == "serie"
    siguiente = (f"\n▶️ La parte 2, {cuando_siguiente()}. Sigue el canal para no perdértela."
                 if (total > 1 and parte == 1 and not es_serie) else "")
    if es_serie:
        siguiente = (f"\n📖 Capítulo {parte} de {total} de la serie «{tema['serie']}»."
                     + (f"\n▶️ El capítulo {parte + 1}, mañana a las 20:00 (hora de España). Sigue el canal para no perderte ninguno."
                        if parte < total else "\n🏁 Último capítulo. ¿Qué accidente quieres en la próxima serie? Escríbelo en comentarios.")
                     + f"\nℹ️ {tema.get('aviso', '')}")
    descripcion = (f"{g['descripcion']}{siguiente}\n\n💬 {pregunta}\n\n"
                   f"📚 Fuentes:\n{fuentes_txt}\n\n🔔 Aviación cada día: vídeos a las 03:00 y 20:00 y carrusel a las 15:00 (hora de España).\n"
                   f"📲 Instagram: {CFG['usuario_instagram']}\n\n{tags_h} {CFG['hashtags']}")
    tags_yt = (g.get("palabras_clave", []) + g.get("tags", []))[:20]
    anterior = "\n⏪ ¿Te perdiste la parte 1? La tienes justo antes en el perfil." if (parte > 1 and not es_serie) else ""
    if es_serie and parte > 1:
        anterior = "\n⏪ Los capítulos anteriores, en el perfil (cada noche a las 20:00)."
    caption = (f"{g['titulo_post']}\n\n{g['texto_post']}{siguiente}{anterior}\n\n💬 {pregunta}\n\n"
               f"{'' if especial else '🎬 Recreación en animación 3D' + chr(10) + chr(10)}"
               f"{tags_h} {CFG['hashtags']}")
    textos = bot.SALIDA / "textos_youtube.txt"
    textos.write_text(f"TITULO:\n{g['titulo_youtube']}\n\nDESCRIPCION:\n{descripcion}\n\n"
                      f"(Súbelo como Short: el vídeo es corto.mp4)\n\nTEXTO INSTAGRAM:\n{caption}\n", encoding="utf-8")
    etiqueta = f"{dt.date.today():%Y%m%d}-{turno()}-{int(time.time())}"
    historia = hacer_historia(corto, bot.SALIDA / "historia.mp4")
    adjuntos = [corto, bot.SALIDA / "miniatura.png", textos, historia]
    video_url = bot.url_publica(adjuntos, etiqueta)
    historia_url = video_url.rsplit("/", 1)[0] + "/historia.mp4"
    media_id = None
    if os.environ.get("IG_TOKEN"):
        media_id = bot.subir_instagram(video_url, caption)
        # Parte 2: avisar en la publicación de la parte 1
        p1 = (estado.get("pendiente") or {}).get("ig_parte1")
        if es_serie:
            p1 = (estado.get("serie") or {}).get("ig_ultimo")
            if p1 and media_id:
                try:
                    bot.comentar_instagram(p1, f"📖 ¡El capítulo {parte} ya está publicado! Lo tienes en el perfil 👉 {CFG['usuario_instagram']}")
                except Exception as ex:
                    log("No se pudo comentar el capítulo anterior:", ex)
        elif parte > 1 and p1:
            try:
                bot.comentar_instagram(p1, f"🎬 ¡La parte {parte} ya está publicada! La tienes en el perfil 👉 {CFG['usuario_instagram']}")
            except Exception as ex:
                log("No se pudo comentar la parte 1:", ex)
        try:  # Story con el arranque del vídeo para llevar gente al Reel
            bot.subir_instagram(historia_url, "", media_type="STORIES")
        except Exception as ex:
            log("No se pudo publicar la story:", ex)
    if os.environ.get("YT_REFRESH_TOKEN"):  # se activa solo en cuanto existen las claves de YouTube
        try:
            yt = bot.youtube()
            bot.subir_youtube(yt, corto, f"{g['titulo_youtube'][:90]} #Shorts", descripcion, tags_yt)
        except Exception as ex:  # un fallo de YouTube nunca debe tumbar lo ya publicado en Instagram
            log("No se pudo subir a YouTube:", str(ex)[:300])
    # actualizar estado
    if media_id:
        estado.setdefault("publicados", []).append(
            {"id": media_id, "categoria": categoria, "tema": tema["id"], "fecha": dt.datetime.utcnow().isoformat()})
        estado["publicados"] = estado["publicados"][-200:]
    if especial:
        pass  # no toca la serie pendiente ni la lista de temas usados
    elif es_serie:
        estado.setdefault("serie", {})
        estado["serie"].update({"capitulo": parte + 1, "ig_ultimo": media_id or estado["serie"].get("ig_ultimo")})
    elif parte < total:
        estado["pendiente"] = {"categoria": categoria, "id": tema["id"], "parte": parte + 1, "ig_parte1": media_id}
    else:
        estado["pendiente"] = None
        estado["usados"].append(tema["id"])
    guardar_estado(estado)
    log("Hecho")


def main():
    fase = sys.argv[sys.argv.index("--fase") + 1] if "--fase" in sys.argv else "todo"
    if fase in ("guion", "todo"):
        fase_guion()
    if fase == "render":
        w = int(os.environ.get("WORKER", "0")); n = int(os.environ.get("WORKERS", "1"))
        fase_render(w, n)
    if fase == "todo":
        fase_render(0, 1)
    if fase in ("publicar", "todo"):
        fase_publicar(os.environ.get("DIR_FOTOGRAMAS"))


if __name__ == "__main__":
    main()
