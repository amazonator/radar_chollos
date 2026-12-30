#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Bot de chollos de Amazon (amazon.es) -> canal de Telegram.

Se ejecuta cada 30 minutos desde GitHub Actions. En cada ejecución:
  1. Si toca (cada 2 h, o más espaciado si no hay ofertas) busca bajadas reales
     de precio con Keepa y las guarda en una cola.
  2. Si toca publicar, coge la mejor oferta de la cola, revalida el precio,
     redacta el post y lo envía a Telegram con tu enlace de afiliado.

Si no hay nada que publicar, no gasta nada (ni IA ni Keepa).
"""
import bisect
import gzip
import hashlib
import html
import json
import math
import os
import re
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

# =====================  AJUSTES (puedes cambiarlos)  =====================
DOMINIO_KEEPA = 9                  # 9 = amazon.es

# Categorías que se vigilan (nombre tal y como aparece en amazon.es)
CATEGORIAS = [
    "Hogar y cocina", "Electrónica", "Informática", "Ropa", "Zapatos y complementos", "Relojes",
    "Belleza", "Salud y cuidado personal", "Deportes y aire libre", "Juguetes y juegos", "Muebles",
]                                  # dentro de algunas se admiten solo ciertos tipos de producto (ver SUBTIPOS)

DESCUENTO_MIN = 21                 # % mínimo de bajada: se exige MÁS del 20 %
DESCUENTO_SOSPECHOSO = 75          # por encima de este % se considera un precio anormalmente bajo y se descarta
PRECIO_MIN = 25                    # euros: el precio final tiene que ser SUPERIOR a esto
PRECIO_MAX = 3000                  # euros
RATING_MIN = 4.0                   # estrellas mínimas del producto
RESENAS_MIN = 100                  # reseñas mínimas del producto
EXIGIR_MARCA = True                # descarta productos sin marca (más riesgo de falsificación)

# "Que interese a la gente"
VENTAS_MES_MIN = 100               # compras estimadas el último mes (dato de Amazon vía Keepa)
RANGO_VENTAS_MAX = 50000           # si Keepa no tiene compras/mes, se exige este ranking como máximo
USAR_MEJORES_VENDIDOS = True       # consulta los "más vendidos" de cada categoría
MEJORES_POR_CATEGORIA = 200        # solo se guardan los 200 primeros de cada categoría
MEJORES_CADA_DIAS = 7              # se actualiza una vez por semana (gasta muchos tokens de Keepa)
MAX_POSTS_MARCA_DIA = 1            # no repetir la misma marca más de 1 vez al día

# Puntuación de 0 a 100 (descuento, precio, ranking de ventas, marca, valoración). Sin comisión.
PUNTUACION_MIN = 50                # por debajo de esta nota el producto se descarta
ROTACION = True                    # evita que una categoría monopolice las publicaciones
ROT_VENTANA = 10                   # se mira la variedad en las últimas 10 publicaciones
ROT_PENAL = 6                      # puntos que se restan por cada vez que la categoría ya salió en la ventana
ROT_BONUS_NUEVA = 5                # puntos extra a una categoría que no ha salido en la ventana
ROT_SALTA = 95                     # una oferta con esta nota o más se salta la rotación

# "Sin variaciones de precio extrañas" (se miran los últimos 90 días)
SALTO_BRUSCO = 0.15                # un cambio de precio de un día a otro se considera brusco si llega a este %
MAX_OSCILACIONES = 10              # nº máximo de cambios bruscos permitidos en 90 días
ESTABILIDAD_MIN = 0.5              # al menos esta fracción de días cerca del precio habitual

# Vendedor
VENDEDOR_PCT_MIN = 95              # % valoración positiva mínima
VENDEDOR_VALORACIONES_MIN = 100    # nº mínimo de valoraciones

# Ritmo
MAX_CANDIDATOS = 40                # productos NUEVOS que se analizan en cada búsqueda
RECORDAR_RECHAZADOS_HORAS = 6      # un producto rechazado no se vuelve a analizar hasta pasado este tiempo
PAGINAS_MAX = 3                    # páginas de ofertas de Keepa que se pueden pedir (150 productos cada una)
MAX_POSTS_DIA = 28                 # 10:00-24:00 cada 30 min = 28 posts como máximo (no hay mínimo)
MIN_MINUTOS_ENTRE_POSTS = 28       # separación mínima entre posts
REPETIR_DIAS = 7                   # no repetir un producto en estos días
HORA_INICIO, HORA_FIN = 10, 24     # publica de 10:00 a 00:00 (hora de Madrid)
BUSQUEDA_INICIO, BUSQUEDA_FIN = 9, 23   # se busca de 9:00 a 23:00 (hora de Madrid)
SCAN_MIN_MINUTOS = 60              # se busca cada hora cuando la cola está bien surtida
SCAN_MAX_MINUTOS = 60              # sin espaciado: se busca cada hora aunque no haya ofertas
SCAN_RAPIDO_MINUTOS = 30           # si la cola se queda corta, se busca cada media hora
COLA_OBJETIVO = 3                  # "cola corta" = menos de estos productos esperando para publicar
MAX_CANDIDATOS_COLA_VACIA = 60     # con la cola vacía se analizan más productos nuevos en cada búsqueda
TOKENS_MIN_RAPIDO = 250            # si a Keepa le quedan menos tokens que esto, no se acelera la búsqueda
CADUCA_COLA_HORAS = 12             # una oferta no publicada en 12 h se descarta

# Ofertas relámpago (solo Telegram)
FLASH_PUBLICAR = False             # False = solo las anota en el registro; True = las publica de verdad
FLASH_DESCUENTO_MIN = 30           # % mínimo de bajada para una oferta relámpago
FLASH_MAX_DIA = 5                  # máximo de relámpagas publicadas al día
FLASH_MIN_RESTANTE_MIN = 30        # solo se publican si les quedan al menos estos minutos
FLASH_MIN_ENTRE_POSTS_MIN = 10     # separación mínima entre relámpagas (no cuentan los 45 min de las normales)
FLASH_SCAN_MINUTOS = 30            # cada cuánto se buscan relámpagas
FLASH_PAGINAS = 2                  # páginas de Keepa (150 ofertas cada una) que se miran por búsqueda
FLASH_MAX_CANDIDATOS = 30          # relámpagas nuevas que se analizan por búsqueda

# Buffer (X y otras redes). Las relámpagas NO se envían a Buffer.
BUFFER_REDES = ["x"]               # redes a las que se envía: "x", "threads", "facebook", "bluesky"...
BUFFER_PUBLICAR = True             # False = solo anota en el registro lo que enviaría; True = lo envía de verdad
BUFFER_MAX_DIA = 14                # máximo de posts al día por red
BUFFER_MIN_NOTA = 70               # solo van a X los chollos con esta nota (0-100) o más; baja la cifra para enviar más
BUFFER_MIN_DESCUENTO = 21          # solo se envían a Buffer los chollos con al menos este % (sube la cifra para enviar solo los mejores)
USAR_IA = False                    # True = una frase extra escrita por IA (necesita ANTHROPIC_API_KEY)
MODELO_IA = os.environ.get("MODELO_IA", "claude-haiku-5-5")
# ==========================================================================

ZONA = ZoneInfo("Europe/Madrid")
RUTA_ESTADO = "data/estado.json"

KEEPA_KEY = os.environ.get("KEEPA_KEY", "")
TAG = os.environ.get("AMAZON_TAG", "")
TG_TOKEN = os.environ.get("TELEGRAM_TOKEN", "")
TG_CHAT = os.environ.get("TELEGRAM_CHAT", "")
ANTHROPIC_KEY = os.environ.get("ANTHROPIC_API_KEY", "")
BUFFER_KEY = os.environ.get("BUFFER_API_KEY", "")


# ----------------------------- utilidades ---------------------------------
def _texto(raw):
    if raw[:2] == b"\x1f\x8b":  # Keepa responde comprimido
        raw = gzip.decompress(raw)
    return raw.decode("utf-8", "replace")


def http(url, datos=None, cabeceras=None):
    cuerpo = None
    cab = dict(cabeceras or {})
    if datos is not None:
        cuerpo = json.dumps(datos).encode("utf-8")
        cab["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=cuerpo, headers=cab)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            raw = r.read()
    except urllib.error.HTTPError as e:
        raise RuntimeError("HTTP %s en %s: %s" % (e.code, url.split("?")[0].split("/bot")[0], _texto(e.read())[:300]))
    return json.loads(_texto(raw))


def minutos_desde(iso, ahora):
    return (ahora - datetime.fromisoformat(iso)).total_seconds() / 60


# ------------------------------- Keepa ------------------------------------
KEEPA_EPOCH_MIN = 21564000         # Keepa cuenta minutos desde 2011-01-01
_AVISOS = set()


# Nombres alternativos con los que Keepa puede llamar a una categoría
SINONIMOS = {
    "Ropa": ["ropa", "moda"],
    "Zapatos y complementos": ["zapatos", "calzado", "complementos"],
    "Muebles": ["muebles"],
}


def _raices_keepa():
    url = "https://api.keepa.com/category?" + urllib.parse.urlencode({
        "key": KEEPA_KEY, "domain": DOMINIO_KEEPA, "category": 0})
    return http(url).get("categories") or {}


def resolver_categorias(e):
    """Busca en Keepa el número interno de las categorías que aún no tenemos."""
    ids = e.setdefault("categorias", {})
    sin = e.setdefault("sin_categoria_2", [])
    raices = None
    for nombre in CATEGORIAS:
        if nombre in ids or nombre in sin:
            continue
        try:
            url = "https://api.keepa.com/search?" + urllib.parse.urlencode({
                "key": KEEPA_KEY, "domain": DOMINIO_KEEPA, "type": "category", "term": nombre})
            cats = http(url).get("categories") or {}
        except Exception as err:
            print("No pude buscar la categoría %s: %s" % (nombre, err))
            continue
        for cid, c in cats.items():
            if (c.get("parent") in (0, None)) and nombre.lower() in (c.get("name") or "").lower():
                ids[nombre] = int(c.get("catId", cid))
                break
        else:
            # Respaldo: mirar la lista de categorías principales de Keepa
            try:
                if raices is None:
                    raices = _raices_keepa()
                    print("Categorías principales en Keepa: %s" % ", ".join(
                        sorted((c.get("name") or "?") for c in raices.values())))
                claves = SINONIMOS.get(nombre, [nombre.lower()])
                for cid, c in raices.items():
                    if any(k in (c.get("name") or "").lower() for k in claves):
                        ids[nombre] = int(c.get("catId", cid))
                        break
            except Exception as err:
                print("No pude leer las categorías principales: %s" % err)
            if nombre not in ids:
                sin.append(nombre)
                print("Categoría no encontrada en Keepa: %s" % nombre)
    print("Categorías vigiladas: %s" % (", ".join(ids) if ids else "ninguna (se buscará en todo Amazon)"))


def actualizar_mejores(e, ahora):
    """Cada semana guarda los más vendidos (solo los primeros) de cada categoría."""
    mv = e.get("mejores") or {}
    if not USAR_MEJORES_VENDIDOS or not e.get("categorias"):
        return
    if mv.get("fecha") and minutos_desde(mv["fecha"], ahora) < MEJORES_CADA_DIAS * 24 * 60:
        return
    asins = set()
    for nombre, cid in [(n, c) for n, c in e["categorias"].items() if n in CATEGORIAS]:
        try:
            url = "https://api.keepa.com/bestsellers?" + urllib.parse.urlencode({
                "key": KEEPA_KEY, "domain": DOMINIO_KEEPA, "category": cid})
            lista = (http(url).get("bestSellersList") or {}).get("asinList") or []
            asins.update(lista[:MEJORES_POR_CATEGORIA])
        except Exception as err:
            print("Más vendidos no disponibles ahora (%s): %s" % (nombre, err))
            break
    if asins:
        e["mejores"] = {"fecha": ahora.isoformat(), "asins": sorted(asins)}
        print("Más vendidos actualizados: %d productos." % len(asins))


_TOKENS = {"n": None}


def _anota_tokens(r):
    n = r.get("tokensLeft")
    if isinstance(n, int):
        _TOKENS["n"] = n


def intervalo_busqueda(e):
    """Cada cuántos minutos toca buscar: más seguido si la cola está corta y quedan tokens de Keepa."""
    tokens = e.get("tokens_keepa")
    if len(e.get("cola") or []) < COLA_OBJETIVO and (tokens is None or tokens >= TOKENS_MIN_RAPIDO):
        return SCAN_RAPIDO_MINUTOS
    return SCAN_MIN_MINUTOS


def ids_vigilados(e):
    ids = e.get("categorias") or {}
    return list(dict.fromkeys(ids[n] for n in CATEGORIAS if n in ids))


def keepa_ofertas(ids_categorias, pagina=0):
    """Pide a Keepa los productos con mayor bajada de precio, los más vendidos primero."""
    seleccion = {
        "page": pagina,
        "domainId": DOMINIO_KEEPA,
        "priceTypes": [1],                                   # precio de producto NUEVO
        "deltaPercentRange": [DESCUENTO_MIN, 100],
        "currentRange": [PRECIO_MIN * 100, PRECIO_MAX * 100],
        "salesRankRange": [1, RANGO_VENTAS_MAX],
        "minRating": int(RATING_MIN * 10),
        "dateRange": 3,                                      # comparar con los últimos 90 días
        "sortType": 3,                                       # los más vendidos primero
        "isRangeEnabled": True,
        "isFilterEnabled": True,
        "hasReviews": True,
        "filterErotic": True,
        "singleVariation": True,
    }
    if ids_categorias:
        seleccion["includeCategories"] = list(ids_categorias)
    r = http("https://api.keepa.com/deal?" + urllib.parse.urlencode({"key": KEEPA_KEY}), seleccion)
    _anota_tokens(r)
    lista = (r.get("deals") or {}).get("dr") or []
    print("Keepa (página %d): %d ofertas preseleccionadas (tokens restantes: %s)" % (pagina + 1, len(lista), r.get("tokensLeft")))
    return [d["asin"] for d in lista if d.get("asin")]


def keepa_productos(asins):
    url = "https://api.keepa.com/product?" + urllib.parse.urlencode({
        "key": KEEPA_KEY, "domain": DOMINIO_KEEPA, "asin": ",".join(asins),
        "stats": 180, "rating": 1, "buybox": 1, "history": 1,
    })
    return http(url).get("products") or []


def keepa_vendedores(ids):
    if not ids:
        return {}
    url = "https://api.keepa.com/seller?" + urllib.parse.urlencode({
        "key": KEEPA_KEY, "domain": DOMINIO_KEEPA, "seller": ",".join(ids),
    })
    return http(url).get("sellers") or {}


def _v(st, clave, i):
    arr = st.get(clave) or []
    return arr[i] if len(arr) > i and arr[i] is not None else -1


def serie_diaria(csv, dias=90):
    """Precio de cada uno de los últimos 90 días (de más antiguo a hoy), sin los días sin precio."""
    if not csv or len(csv) < 2:
        return []
    tiempos, precios = csv[0::2], csv[1::2]
    ahora_k = int(time.time() / 60) - KEEPA_EPOCH_MIN
    serie = []
    for d in range(dias, -1, -1):
        i = bisect.bisect_right(tiempos, ahora_k - d * 1440) - 1
        if 0 <= i < len(precios) and precios[i] > 0:
            serie.append(precios[i])
    return serie


# ------------------------- Puntuación de ofertas ---------------------------
MARCAS_LIDER = [   # marcas líderes muy reconocidas: 10 puntos
    "apple", "samsung", "sony", "nike", "adidas", "dyson", "bosch", "philips", "lego", "lg", "bose",
    "xiaomi", "nintendo", "microsoft", "garmin", "l oreal", "nivea", "logitech", "braun", "makita",
    "dewalt", "jbl", "oral b", "the north face", "levi s",
]
MARCAS_CONOCIDAS = [   # resto de tu lista de marcas prioritarias: 8 puntos
    "lenovo", "asus", "acer", "hp", "dell", "tp link", "anker", "kingston", "crucial", "sandisk",
    "western digital", "cecotec", "de longhi", "ninja", "moulinex", "tefal", "rowenta", "krups", "taurus",
    "karcher", "russell hobbs", "cerave", "la roche posay", "the ordinary", "garnier", "maybelline",
    "remington", "foreo", "puma", "new balance", "asics", "skechers", "under armour", "tommy hilfiger",
    "calvin klein", "columbia", "salomon", "sennheiser", "marshall", "soundcore", "einhell",
    "black decker", "stanley", "worx", "metabo", "playmobil", "mattel", "hasbro", "fisher price",
    "ravensburger", "nerf", "coleman", "decathlon", "royal canin", "purina", "pedigree",
    "philips avent", "chicco", "maxi cosi", "dodot", "samsonite", "american tourister", "eastpak",
    "travelite", "cabin max",
    "jack jones", "guess", "lacoste", "ralph lauren", "hugo boss", "champion", "reebok", "vans", "converse",
    "timberland", "hoka", "crocs", "birkenstock", "superdry", "pepe jeans", "wrangler", "lee", "fila",
    "kappa", "umbro", "mizuno", "brooks", "huawei", "oppo", "realme", "oneplus", "google", "hisense",
    "tcl", "panasonic", "jabra", "beats", "amazon", "canon", "nikon", "gopro", "dji", "siemens", "balay",
    "aeg", "electrolux", "whirlpool", "candy", "beko", "haier", "roborock", "irobot", "eufy", "ecovacs",
    "dreame", "shark", "miele", "bissell", "kenwood", "smeg", "nespresso", "ghd", "babyliss", "wilson",
    "head", "babolat", "fitbit", "polar", "suunto", "bowflex", "ikea", "flexispot", "songmics", "funko",
    "schleich", "clementoni", "educa", "bandai", "hot wheels", "barbie", "pokemon", "casio", "seiko",
    "fossil", "citizen", "tissot", "amazfit", "oral b", "revlon", "paco rabanne", "carolina herrera",
    "calvin klein", "hugo boss", "dior", "chanel", "yves saint laurent",
]


def _norm(t):
    t = unicodedata.normalize("NFKD", t or "").encode("ascii", "ignore").decode().lower()
    return " ".join(re.sub(r"[^a-z0-9]+", " ", t).split())


def _en_lista(marca, lista):
    n = " " + _norm(marca) + " "
    return any(" " + m + " " in n for m in lista)


# ------------------- Categorías permitidas y exclusiones --------------------
# Dentro de estas categorías solo se admiten productos cuyo árbol de categorías (sin la raíz)
# contenga alguna de estas palabras. Las que no aparecen aquí se admiten enteras.
SUBTIPOS = {
    "hogar y cocina": ["mueble", "electrodomestic", "aspirad", "robot", "cafeter", "freidora", "cocina de",
                       "pequeno electro", "batidora", "microondas", "plancha", "ventilador", "climatiz",
                       "purificador", "humidificador", "lavadora", "frigorific", "nevera", "lavavajillas"],
    "belleza": ["perfum", "fragancia", "secador", "plancha", "depilad", "afeitad", "cepillo", "moldeador",
                "rizador", "styler", "cuidado del cabello", "cuidado personal"],
    "salud y cuidado personal": ["cepillo", "afeitad", "depilad", "maquinill", "dental", "irrigador",
                                 "cuidado personal"],
    "juguetes y juegos": ["juegos de mesa", "construccion", "coleccion", "figura", "lego", "pokemon", "harry potter"],
}
MARCAS_JUGUETES = ["lego", "playmobil", "mattel", "hasbro", "ravensburger", "nintendo", "pokemon", "funko",
                   "schleich", "clementoni", "educa", "bandai", "hot wheels", "barbie", "disney", "fisher price"]
PALABRAS_EXCLUIDAS = [   # si aparece en el árbol de categorías del producto, se descarta
    "libros", "kindle", "alimentacion", "bebidas", "papeleria", "oficina y papeleria", "fundas",
    "carcasas", "cables", "adaptadores", "termos", "botellas", "decoracion", "higiene", "merchandising",
    "protectores de pantalla", "pilas", "bolis", "boligrafos", "accesorios para movil",
]


def _arbol(p):
    return [_norm(n.get("name", "")) for n in (p.get("categoryTree") or []) if isinstance(n, dict)]


def categoria_permitida(p):
    """Devuelve (True, '') o (False, motivo) según las categorías autorizadas y las exclusiones."""
    arbol = _arbol(p)
    if not arbol:
        return True, ""                      # Keepa no dio categorías: no se descarta por esto
    for nodo in arbol:
        for palabra in PALABRAS_EXCLUIDAS:
            if palabra in nodo:
                return False, "categoría excluida (%s)" % palabra
    raiz = arbol[0]
    marca = p.get("brand") or ""
    if raiz in ("ropa", "zapatos y complementos"):
        if not (_en_lista(marca, MARCAS_LIDER) or _en_lista(marca, MARCAS_CONOCIDAS)):
            return False, "ropa o calzado de marca poco reconocida"
        return True, ""
    palabras = SUBTIPOS.get(raiz)
    if palabras:
        resto = arbol[1:]
        titulo = _norm(p.get("title") or "")
        if raiz == "juguetes y juegos" and (_en_lista(marca, MARCAS_JUGUETES) or "pokemon" in titulo
                                             or "harry potter" in titulo or " lego " in " " + titulo + " "):
            return True, ""
        if not resto:
            return True, ""                  # no sabemos el subtipo: no se descarta por esto
        if not any(w in nodo for nodo in resto for w in palabras):
            return False, "tipo de producto no autorizado en %s" % raiz
    return True, ""


def pts_descuento(d):
    for lim, pts in ((60, 35), (50, 32), (40, 29), (35, 26), (30, 23), (25, 19), (21, 14)):
        if d >= lim:
            return pts
    return 0


def pts_precio(euros):
    if euros >= 1000:
        return 7
    if euros >= 500:
        return 9
    if euros >= 100:
        return 10
    if euros >= 50:
        return 9
    if euros >= 30:
        return 7
    return 4


def pts_ranking(rango, top, ventas):
    if rango and rango > 0:
        pts = 5                                      # tiene ranking, pero bajo
        for lim, p in ((10, 23), (50, 21), (100, 18), (500, 14), (1000, 10), (5000, 7)):
            if rango <= lim:
                pts = p
                break
    else:
        pts = 4                                      # sin ranking verificable
    return max(pts, 16) if top else pts              # estar en los 200 más vendidos de su categoría


def pts_marca(marca, resenas):
    if _en_lista(marca, MARCAS_LIDER):
        return 20
    if _en_lista(marca, MARCAS_CONOCIDAS):
        return 17
    return 8 if resenas >= 1000 else 2               # no está en la lista: emergente o desconocida


def pts_valoracion(r):
    for lim, pts in ((4.7, 10), (4.5, 9), (4.3, 7), (4.0, 5)):
        if r >= lim:
            return pts
    return 0


def etiqueta(score):
    for lim, txt in ((90, "EXCEPCIONAL"), (80, "MUY BUENA"), (70, "INTERESANTE"), (60, "SECUNDARIA")):
        if score >= lim:
            return txt
    return "FLOJA"


def categoria_principal(p):
    arbol = p.get("categoryTree") or []
    if arbol and isinstance(arbol[0], dict) and arbol[0].get("name"):
        return arbol[0]["name"]
    return ""


def evaluar(p, vendedores, mejores=frozenset(), descuento_min=None):
    """Aplica todos los filtros. Devuelve (oferta, None) o (None, motivo_de_rechazo)."""
    st = p.get("stats") or {}
    if not st:
        return None, "sin datos de precio"
    if p.get("isAdultProduct"):
        return None, "producto para adultos"
    if EXIGIR_MARCA and not p.get("brand"):
        return None, "producto sin marca"
    permitida, motivo_cat = categoria_permitida(p)
    if not permitida:
        return None, motivo_cat

    # --- Historial de precio NUEVO (tipo 1) ---
    a30, a90, a180 = (_v(st, k, 1) for k in ("avg30", "avg90", "avg180"))
    if min(a30, a90, a180) <= 0:
        return None, "historial insuficiente"

    # --- Precio que paga realmente el cliente: el de la Buy Box ---
    bb = st.get("buyBoxPrice")
    if not bb or bb <= 0:
        return None, "sin Buy Box (nadie lo vende de forma clara)"
    envio = st.get("buyBoxShipping") or 0
    actual = bb + (envio if envio > 0 else 0)

    # --- Variaciones extrañas (con el historial día a día) ---
    csv = p.get("csv") or []
    serie = serie_diaria(csv[1]) if len(csv) > 1 else []
    mediana = None
    minimo90 = False
    if serie:
        if len(serie) < 45:
            return None, "historial demasiado corto"
        orden = sorted(serie)
        mediana = orden[len(orden) // 2]
        saltos = sum(1 for x, y in zip(serie, serie[1:]) if abs(y / x - 1) >= SALTO_BRUSCO)
        if saltos > MAX_OSCILACIONES:
            return None, "precio muy cambiante"
        cerca = sum(1 for x in serie if abs(x / mediana - 1) <= 0.15) / len(serie)
        if cerca < ESTABILIDAD_MIN:
            return None, "sin precio habitual estable"
        minimo90 = actual <= min(serie) * 1.03
    elif "csv" not in _AVISOS:
        _AVISOS.add("csv")
        print("AVISO: Keepa no devolvió el historial día a día; se omiten los filtros de estabilidad.")

    # --- Bajada real: contra la referencia MÁS BAJA (evita precios inflados) ---
    ref = min(a90, a180, mediana or a90)
    descuento = round((1 - actual / ref) * 100)
    if descuento < (DESCUENTO_MIN if descuento_min is None else descuento_min):
        return None, "descuento insuficiente"
    if a30 > ref * 1.2:
        return None, "posible subida de precio previa"
    if a30 < ref * 0.85:
        return None, "no es una bajada reciente"
    if not (PRECIO_MIN < actual / 100 <= PRECIO_MAX):
        return None, "fuera de rango de precio (hay que superar %d €)" % PRECIO_MIN
    if descuento > DESCUENTO_SOSPECHOSO:
        return None, "descuento sospechoso (más de %d %%)" % DESCUENTO_SOSPECHOSO

    # --- Producto real y valorado ---
    rating = _v(st, "current", 16) / 10
    resenas = _v(st, "current", 17)
    if rating < RATING_MIN or resenas < RESENAS_MIN:
        return None, "pocas reseñas o valoración baja"

    # --- Que interese a la gente: ventas, ranking y tendencia ---
    ventas = p.get("monthlySold")
    ventas = ventas if (ventas is not None and ventas >= 0) else None
    rango, rango90 = _v(st, "current", 3), _v(st, "avg90", 3)
    if ventas is not None:
        if ventas < VENTAS_MES_MIN:
            return None, "pocas ventas"
    elif not (0 < rango <= RANGO_VENTAS_MAX):
        return None, "poco vendido"
    tendencia = min(rango90 / rango, 3.0) if rango > 0 and rango90 > 0 else 1.0
    top = p["asin"] in mejores

    # --- Vendedor: Amazon, o FBA con buena reputación ---
    vendedor = "Amazon"
    if not st.get("buyBoxIsAmazon"):
        sid = st.get("buyBoxSellerId")
        if not sid:
            return None, "sin vendedor claro"
        if not st.get("buyBoxIsFBA"):
            return None, "vendedor sin FBA"
        s = vendedores.get(sid) or {}
        pct, n = s.get("currentRating", -1), s.get("currentRatingCount", -1)
        if pct < VENDEDOR_PCT_MIN or n < VENDEDOR_VALORACIONES_MIN:
            return None, "vendedor poco fiable o sin datos"
        vendedor = s.get("sellerName") or "vendedor verificado"

    imagenes = (p.get("imagesCSV") or "").split(",")
    imagen = "https://m.media-amazon.com/images/I/" + imagenes[0] if imagenes and imagenes[0] else ""
    puntos = {
        "descuento": pts_descuento(descuento),
        "precio": pts_precio(actual / 100),
        "ranking": pts_ranking(rango, top, ventas),
        "marca": pts_marca(p.get("brand") or "", resenas),
        "valoracion": pts_valoracion(rating),
    }
    score = float(sum(puntos.values()))                  # máximo 100
    if descuento_min is None and score < PUNTUACION_MIN:
        return None, "puntuación baja (menos de %d)" % PUNTUACION_MIN
    return {
        "asin": p["asin"], "titulo": p.get("title") or p["asin"], "imagen": imagen,
        "marca": (p.get("brand") or "").strip(),
        "descuento": descuento, "rating": rating, "resenas": resenas, "ventas": ventas,
        "tendencia": round(tendencia, 2), "top": top, "vendedor": vendedor, "minimo90": minimo90,
        "score": score, "puntos": puntos, "categoria": categoria_principal(p),
        "confianza": 3 if vendedor == "Amazon" else (2 if _norm(p.get("brand") or "") and _norm(p.get("brand") or "") in _norm(vendedor) else 1),
        "rango": rango if rango and rango > 0 else None, "precio": round(actual / 100, 2),
        "precio_antes": round(ref / 100, 2),
    }, None


def ids_vendedores(prods):
    ids = set()
    for p in prods:
        st = p.get("stats") or {}
        if st.get("buyBoxSellerId") and not st.get("buyBoxIsAmazon"):
            ids.add(st["buyBoxSellerId"])
    return sorted(ids)


# ------------------------------- Post -------------------------------------
def generar_gancho(o):
    """Una sola llamada a la IA (modelo pequeño). Si falla o no hay clave, se usa plantilla."""
    if not ANTHROPIC_KEY:
        return None
    prompt = (
        "Escribe UNA frase corta (máximo 140 caracteres) en español de España para un canal de "
        "chollos, presentando este producto de forma atractiva y natural. Máximo 1 emoji. "
        "No inventes características, marcas ni cifras que no estén en el título. "
        "No incluyas precios, enlaces ni hashtags. Devuelve solo la frase.\n\n"
        "Título: %s\nBajada de precio: %d%%" % (o["titulo"][:200], o["descuento"])
    )
    try:
        r = http("https://api.anthropic.com/v1/messages", {
            "model": MODELO_IA, "max_tokens": 120,
            "messages": [{"role": "user", "content": prompt}],
        }, {"x-api-key": ANTHROPIC_KEY, "anthropic-version": "2023-06-01"})
        texto = "".join(b.get("text", "") for b in r.get("content", [])).strip()
        return texto[:200] or None
    except Exception as e:  # nunca debe romper la publicación
        print("IA no disponible, uso plantilla:", e)
        return None


TITULARES = {   # según la bajada; se elige uno de forma estable por producto
    50: ["💥 ¡¡MEGA REBAJA!! 💥", "🚨 ¡¡SUPERCHOLLO!! 🚨"],
    40: ["🔥 ¡¡DESCUENTAZO!! 🔥", "🚨 ¡¡OFERTÓN!! 🚨"],
    0:  ["⚡ ¡¡OFERTÓN!! ⚡", "🔥 ¡¡CHOLLAZO!! 🔥"],
}


def titulo_corto(t, n=90):
    t = " ".join(t.split())
    if len(t) <= n:
        return t
    return t[:n].rsplit(" ", 1)[0].rstrip(",.;:-– ") + "…"


TITULARES_NORMALES = ["¡¡OFERTÓN!!", "¡¡CHOLLAZO!!", "¡¡SUPEROFERTA!!"]
FRASES_PRISA = [
    "⏳ ¡RÁPIDO! HASTA AGOTAR EXISTENCIAS",
    "🏃 ¡CORRE, LAS OFERTAS NO DURAN PARA SIEMPRE!",
    "⚡ ¡APROVECHA AHORA, NO TE LO PIERDAS!",
]


def _corto(texto, n=90):
    texto = " ".join(texto.split())
    if len(texto) <= n:
        return texto
    return texto[:n].rsplit(" ", 1)[0] + "…"


def euros(x):
    """1299.9 -> '1.299,90 €' (formato español)."""
    t = "{:,.2f}".format(x).replace(",", "X").replace(".", ",").replace("X", ".")
    return t + " €"


def precio_antes(o):
    if o.get("precio_antes"):
        return o["precio_antes"]
    return round(o["precio"] / (1 - o["descuento"] / 100), 2)


EMOJI_TITULAR = {"¡¡MEGA REBAJA!!": "💥", "¡¡DESCUENTAZO!!": "🔥", "¡¡OFERTÓN!!": "🚨",
                 "¡¡CHOLLAZO!!": "🔥", "¡¡SUPEROFERTA!!": "💥", "¡¡OFERTA RELÁMPAGO!!": "⚡"}


def titular_emoji(palabra):
    """La palabra del titular entre DOS emojis (el mismo a cada lado) y nada más."""
    e = EMOJI_TITULAR.get(palabra, "🔥")
    return "%s %s %s" % (e, palabra, e)


def construir_post(o):
    link = "https://www.amazon.es/dp/%s?tag=%s" % (o["asin"], TAG)
    var = sum(ord(ch) for ch in o["asin"])            # variedad estable por producto
    if o["descuento"] >= 50:
        titular = "¡¡MEGA REBAJA!!"
    elif o["descuento"] >= 40:
        titular = "¡¡DESCUENTAZO!!"
    else:
        titular = TITULARES_NORMALES[var % len(TITULARES_NORMALES)]
    lineas = [
        "<b>%s</b>" % titular_emoji(titular),
        "",
        "<b>%s</b>" % html.escape(_corto(o["titulo"])),
    ]
    gancho = generar_gancho(o) if USAR_IA else None
    if gancho:
        lineas += ["", "<i>%s</i>" % html.escape(gancho)]
    lineas += ["", "❌ Antes: <s>%s</s>" % euros(precio_antes(o)),
               "✅ Ahora: <b>%s</b> (-%d%%)" % (euros(o["precio"]), o["descuento"])]
    lineas += ["", "⭐ %.1f/5 · %d reseñas" % (o["rating"], o["resenas"])]
    if o.get("ventas"):
        lineas.append("🛒 %d+ compras el último mes" % o["ventas"])
    if o.get("top"):
        lineas.append("🏆 Entre los más vendidos de su categoría")
    lineas += [
        "🏪 Vendido por %s" % html.escape(o["vendedor"]),
        "",
        "<b>%s</b>" % FRASES_PRISA[var % len(FRASES_PRISA)],
        "",
        '👉 <a href="%s">¡COMPRAR EN AMAZON!</a>' % link,
        "",
        "<i>Enlace afiliado. El precio puede cambiar.</i>",
    ]
    return "\n".join(lineas)


def telegram_enviar(o, texto):
    base = "https://api.telegram.org/bot%s/" % TG_TOKEN
    if o.get("imagen"):
        http(base + "sendPhoto", {"chat_id": TG_CHAT, "photo": o["imagen"],
                                  "caption": texto[:1024], "parse_mode": "HTML"})
    else:
        http(base + "sendMessage", {"chat_id": TG_CHAT, "text": texto, "parse_mode": "HTML",
                                    "disable_web_page_preview": False})


# ------------------------------- Estado -----------------------------------
def cargar():
    try:
        with open(RUTA_ESTADO, encoding="utf-8") as f:
            e = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        e = {}
    if len((e.get("mejores") or {}).get("asins", [])) > 20000:
        print("Aviso: lista de más vendidos demasiado grande; se descarta y se recalculará.")
        e["mejores"] = {}
    e.setdefault("cola", [])
    e.setdefault("publicados", {})
    e.setdefault("ultimo_scan", None)
    e.setdefault("ultimo_post", None)
    e.setdefault("intervalo_scan_min", SCAN_MIN_MINUTOS)
    e.setdefault("dia", {"fecha": "", "n": 0})
    return e


def guardar(e):
    os.makedirs(os.path.dirname(RUTA_ESTADO), exist_ok=True)
    with open(RUTA_ESTADO, "w", encoding="utf-8") as f:
        json.dump(e, f, indent=1, ensure_ascii=False)


# ------------------------------- Lógica -----------------------------------
def escanear(e, ahora):
    resolver_categorias(e)
    mejores = set((e.get("mejores") or {}).get("asins", []))
    ya = set(e["publicados"]) | {o["asin"] for o in e["cola"]}
    rechazados = e.setdefault("rechazados", {})
    for a in [a for a, f in rechazados.items() if minutos_desde(f, ahora) >= RECORDAR_RECHAZADOS_HORAS * 60]:
        del rechazados[a]                       # ya pasó el tiempo: se vuelve a poder analizar
    ids_cat = ids_vigilados(e)
    candidatos, omitidos = [], 0
    for pagina in range(PAGINAS_MAX):
        try:
            lista = keepa_ofertas(ids_cat, pagina)
        except Exception as err:
            if pagina == 0:
                raise
            print("No pude pedir más páginas de ofertas:", err)
            break
        if not lista:
            break
        for a in lista:
            if a in ya or a in candidatos:
                continue
            if a in rechazados:
                omitidos += 1
                continue
            candidatos.append(a)
        if len(candidatos) >= (MAX_CANDIDATOS_COLA_VACIA if not e["cola"] else MAX_CANDIDATOS):
            break
    limite = MAX_CANDIDATOS_COLA_VACIA if not e["cola"] else MAX_CANDIDATOS
    candidatos = candidatos[:limite]
    if omitidos:
        print("Se omiten %d productos ya rechazados en las últimas %d horas." % (omitidos, RECORDAR_RECHAZADOS_HORAS))
    nuevas, motivos = [], Counter()
    if candidatos:
        prods = keepa_productos(candidatos)
        vend = keepa_vendedores(ids_vendedores(prods))
        for p in prods:
            o, motivo = evaluar(p, vend, mejores)
            if o:
                o["añadido"] = ahora.isoformat()
                nuevas.append(o)
            else:
                motivos[motivo] += 1
                rechazados[p["asin"]] = ahora.isoformat()
    e["cola"].extend(nuevas)
    e["ultimo_scan"] = ahora.isoformat()
    e["intervalo_scan_min"] = intervalo_busqueda(e)
    print("Búsqueda: %d analizados, %d aprobados. Próxima en ~%d min."
          % (len(candidatos), len(nuevas), e["intervalo_scan_min"]))
    for m, n in motivos.most_common():
        print("   rechazados (%d): %s" % (n, m))
    actualizar_mejores(e, ahora)
    for o in nuevas:
        pt = o["puntos"]
        print("   ✔ %s  -%d%%  %.1f€  nota=%.0f (%s)  [dto %d, precio %d, ranking %d, marca %d, valor. %d]  %s · %s" % (
            o["asin"], o["descuento"], o["precio"], o["score"], etiqueta(o["score"]),
            pt["descuento"], pt["precio"], pt["ranking"], pt["marca"], pt["valoracion"],
            o["categoria"] or "?", o["titulo"][:40]))


# ------------------------------ Ofertas relámpago -------------------------
def _ts_keepa(minutos):
    """Minutos de Keepa -> segundos Unix."""
    return (minutos + KEEPA_EPOCH_MIN) * 60


def _reclamado(d):
    """% de unidades ya reclamadas de una oferta relámpago, si Keepa lo envía (si no, None)."""
    for fuente in (d, d.get("dealDetails"), d.get("lightningDeal")):
        if isinstance(fuente, dict):
            v = fuente.get("percentClaimed")
            if isinstance(v, (int, float)) and 0 <= v <= 100:
                return int(v)
    return None


def keepa_ofertas_flash(ids_categorias, pagina=0):
    """Ofertas recientes (últimas 24 h) con bajada mínima; luego nos quedamos con las relámpago."""
    seleccion = {
        "page": pagina,
        "domainId": DOMINIO_KEEPA,
        "priceTypes": [1],
        "deltaPercentRange": [FLASH_DESCUENTO_MIN, 100],
        "currentRange": [PRECIO_MIN * 100, PRECIO_MAX * 100],
        "salesRankRange": [1, RANGO_VENTAS_MAX],
        "minRating": int(RATING_MIN * 10),
        "dateRange": 0,                                      # últimas 24 horas
        "sortType": 1,                                       # lo más reciente primero
        "isRangeEnabled": True,
        "isFilterEnabled": True,
        "hasReviews": True,
        "filterErotic": True,
        "singleVariation": True,
    }
    if ids_categorias:
        seleccion["includeCategories"] = list(ids_categorias)
    r = http("https://api.keepa.com/deal?" + urllib.parse.urlencode({"key": KEEPA_KEY}), seleccion)
    lista = (r.get("deals") or {}).get("dr") or []
    _anota_tokens(r)
    print("Keepa flash (página %d): %d ofertas recientes (tokens restantes: %s)"
          % (pagina + 1, len(lista), r.get("tokensLeft")))
    return lista


def escanear_flash(e, ahora, forzar=False):
    ult = e.get("flash_ultimo_scan")
    if not forzar and ult and minutos_desde(ult, ahora) < FLASH_SCAN_MINUTOS - 10:
        return
    e["flash_ultimo_scan"] = ahora.isoformat()
    cola = e.setdefault("flash_cola", [])
    vistos = e.setdefault("flash_vistos", {})
    for a in [a for a, f in vistos.items() if minutos_desde(f, ahora) >= 24 * 60]:
        del vistos[a]
    ya = set(e["publicados"]) | {o["asin"] for o in cola}
    ids_cat = ids_vigilados(e)
    ahora_ts = ahora.timestamp()
    revisadas = relampago = 0
    cands, muestra = {}, None
    for pagina in range(FLASH_PAGINAS):
        try:
            lista = keepa_ofertas_flash(ids_cat, pagina)
        except Exception as err:
            if pagina == 0:
                raise
            print("No pude pedir más páginas de ofertas flash:", err)
            break
        if not lista:
            break
        for d in lista:
            if not isinstance(d, dict) or not d.get("asin"):
                continue
            revisadas += 1
            fin = d.get("lightningEnd") or 0
            if fin <= 0:
                continue                                     # no es una oferta relámpago
            relampago += 1
            if muestra is None:
                muestra = sorted(d.keys())
            if (_ts_keepa(fin) - ahora_ts) / 60 < FLASH_MIN_RESTANTE_MIN:
                continue                                     # le queda muy poco tiempo
            a = d["asin"]
            if a in ya or a in vistos or a in cands:
                continue
            cands[a] = {"fin": _ts_keepa(fin), "reclamado": _reclamado(d)}
        if len(lista) < 150:
            break
    print("Flash: %d ofertas revisadas, %d son relámpago, %d nuevas con tiempo suficiente."
          % (revisadas, relampago, len(cands)))
    if muestra:
        print("   campos que envía Keepa en una relámpago: %s" % ", ".join(muestra))
    if not cands:
        return
    lote = list(cands)[:FLASH_MAX_CANDIDATOS]
    for a in lote:
        vistos[a] = ahora.isoformat()
    prods = keepa_productos(lote)
    vend = keepa_vendedores(ids_vendedores(prods))
    mejores = set((e.get("mejores") or {}).get("asins", []))
    motivos = Counter()
    for p in prods:
        o, motivo = evaluar(p, vend, mejores, FLASH_DESCUENTO_MIN)
        if not o:
            motivos[motivo] += 1
            continue
        dato = cands[p["asin"]]
        o.update(flash=True, fin=dato["fin"], reclamado=dato["reclamado"], añadido=ahora.isoformat())
        cola.append(o)
        print("   ⚡ %s  -%d%%  termina %s  reclamado=%s  %s" % (
            o["asin"], o["descuento"], datetime.fromtimestamp(o["fin"], ZONA).strftime("%H:%M"),
            o["reclamado"], o["titulo"][:50]))
    for m, n in motivos.most_common():
        print("   flash rechazadas (%d): %s" % (n, m))


def construir_post_flash(o, ahora):
    link = "https://www.amazon.es/dp/%s?tag=%s" % (o["asin"], TAG)
    quedan = max(int((o["fin"] - ahora.timestamp()) / 60), 0)
    h, m = divmod(quedan, 60)
    texto_quedan = ("%d h %02d min" % (h, m)) if h else ("%d min" % m)
    fin_local = datetime.fromtimestamp(o["fin"], ZONA)
    dia = "hoy" if fin_local.date() == ahora.astimezone(ZONA).date() else "mañana"
    lineas = [
        "<b>%s</b>" % titular_emoji("¡¡OFERTA RELÁMPAGO!!"),
        "",
        "<b>%s</b>" % html.escape(_corto(o["titulo"])),
        "",
        "❌ Antes: <s>%s</s>" % euros(precio_antes(o)),
        "✅ Ahora: <b>%s</b> (-%d%%)" % (euros(o["precio"]), o["descuento"]),
        "",
        "⏳ <b>¡SOLO QUEDAN %s!</b>" % texto_quedan,
        "🕒 Termina %s a las %s" % (dia, fin_local.strftime("%H:%M")),
    ]
    unidades = "📦 <b>¡UNIDADES LIMITADAS!</b>"
    if o.get("reclamado") is not None:
        unidades += " · %d%% ya reclamado" % o["reclamado"]
    lineas += [unidades, "<i>Si se agota el stock, la oferta termina antes.</i>", "",
               "⭐ %.1f/5 · %d reseñas" % (o["rating"], o["resenas"])]
    if o.get("ventas"):
        lineas.append("🛒 %d+ compras el último mes" % o["ventas"])
    lineas += [
        "🏪 Vendido por %s" % html.escape(o["vendedor"]),
        "",
        '👉 <a href="%s">¡COMPRAR AHORA EN AMAZON!</a>' % link,
        "",
        "<i>Enlace afiliado. El precio puede cambiar.</i>",
    ]
    return "\n".join(lineas)


def publicar_flash(e, ahora, prueba):
    cola = e.setdefault("flash_cola", [])
    ahora_ts = ahora.timestamp()
    cola[:] = [o for o in cola if (o["fin"] - ahora_ts) / 60 >= FLASH_MIN_RESTANTE_MIN]
    if not cola:
        return
    local = ahora.astimezone(ZONA)
    if not (HORA_INICIO <= local.hour < HORA_FIN):
        return
    fecha = local.strftime("%Y-%m-%d")
    if e["dia"].get("fecha") != fecha:
        e["dia"] = {"fecha": fecha, "n": 0, "marcas": []}
    solo_registro = prueba or not FLASH_PUBLICAR
    if not solo_registro:
        if e["dia"].get("flash", 0) >= FLASH_MAX_DIA:
            print("Flash: tope diario alcanzado.")
            return
        ult = e.get("flash_ultimo_post")
        if ult and minutos_desde(ult, ahora) < FLASH_MIN_ENTRE_POSTS_MIN:
            return
    mejores = set((e.get("mejores") or {}).get("asins", []))
    for _ in range(3):
        if not cola:
            return
        cola.sort(key=lambda x: x["score"], reverse=True)
        item = cola[0]
        prods = keepa_productos([item["asin"]])
        o = None
        if prods:
            vend = keepa_vendedores(ids_vendedores(prods))
            o, _motivo = evaluar(prods[0], vend, mejores, FLASH_DESCUENTO_MIN)
        if not o:
            print("Flash descartada (ya no es chollo o se ha agotado): %s" % item["asin"])
            cola.remove(item)
            continue
        o.update(flash=True, fin=item["fin"], reclamado=item.get("reclamado"))
        texto = construir_post_flash(o, ahora)
        cola.remove(item)
        if solo_registro:
            print("\n===== FLASH (solo registro, no se publica): este post se habría enviado =====\n%s\n=====\n" % texto)
            return
        telegram_enviar(o, texto)
        e["cola"] = [x for x in e["cola"] if x["asin"] != o["asin"]]
        e["publicados"][o["asin"]] = ahora.isoformat()
        e["flash_ultimo_post"] = ahora.isoformat()
        e["dia"]["flash"] = e["dia"].get("flash", 0) + 1
        print("Publicada oferta relámpago: %s (-%d%%)" % (o["asin"], o["descuento"]))
        return


# --------------------------------- Buffer ---------------------------------
BUFFER_URL = "https://api.buffer.com"
SERVICIOS = {          # nombre de la red en nuestros ajustes -> nombre del servicio en Buffer
    "x": ("twitter", "x"), "threads": ("threads",), "facebook": ("facebook",),
    "instagram": ("instagram",), "pinterest": ("pinterest",), "bluesky": ("bluesky",),
    "mastodon": ("mastodon",), "linkedin": ("linkedin",),
}


def buffer_llamar(consulta, variables=None):
    datos = {"query": consulta}
    if variables:
        datos["variables"] = variables
    r = http(BUFFER_URL, datos, {"Authorization": "Bearer " + BUFFER_KEY, "User-Agent": "Mozilla/5.0"})
    if r.get("errors"):
        raise RuntimeError("Buffer: " + "; ".join(str(x.get("message", "?")) for x in r["errors"])[:300])
    return r.get("data") or {}


def buffer_canales(e, ahora):
    """Averigua (una vez por semana) qué canales tienes conectados en Buffer."""
    b = e.setdefault("buffer", {})
    if b.get("canales") is not None and b.get("fecha") and minutos_desde(b["fecha"], ahora) < 7 * 24 * 60:
        return b["canales"]
    orgs = ((buffer_llamar("query { account { organizations { id name } } }").get("account") or {})
            .get("organizations") or [])
    canales, todos = {}, []
    for org in orgs:
        consulta = ("query { channels(input: {organizationId: %s}) { id name displayName service isQueuePaused } }"
                    % json.dumps(org["id"]))
        for ch in buffer_llamar(consulta).get("channels") or []:
            servicio = (ch.get("service") or "").lower()
            todos.append("%s (%s)" % (ch.get("displayName") or ch.get("name"), servicio))
            for red, nombres in SERVICIOS.items():
                if red in BUFFER_REDES and servicio in nombres:
                    canales.setdefault(red, []).append({"id": ch["id"], "nombre": ch.get("displayName") or ch.get("name")})
    b["canales"], b["fecha"] = canales, ahora.isoformat()
    print("Buffer: canales conectados en tu cuenta: %s" % (", ".join(todos) or "ninguno"))
    for red in BUFFER_REDES:
        print("Buffer: para %s se usará: %s" % (red, ", ".join(c["nombre"] for c in canales.get(red, [])) or "NINGÚN CANAL"))
    return canales


def buffer_crear_post(canal_id, texto, imagen=None):
    consulta = ("mutation CreatePost($input: CreatePostInput!) { createPost(input: $input) { "
                "... on PostActionSuccess { post { id dueAt } } ... on MutationError { message } } }")
    entrada = {"channelId": canal_id, "text": texto, "schedulingType": "automatic", "mode": "addToQueue"}
    if imagen:
        entrada["assets"] = [{"image": {"url": imagen}}]
    r = buffer_llamar(consulta, {"input": entrada}).get("createPost") or {}
    if r.get("message"):
        raise RuntimeError("Buffer rechazó el post: %s" % r["message"])
    return (r.get("post") or {}).get("id")


def _titular_plano(o):
    if o["descuento"] >= 50:
        return "¡¡MEGA REBAJA!!"
    if o["descuento"] >= 40:
        return "¡¡DESCUENTAZO!!"
    return TITULARES_NORMALES[sum(ord(ch) for ch in o["asin"]) % len(TITULARES_NORMALES)]


def texto_red(o, red):
    """Texto plano (sin formato) adaptado a cada red."""
    link = "https://www.amazon.es/dp/%s?tag=%s" % (o["asin"], TAG)
    if red == "x":                      # 280 caracteres; un enlace cuenta como 23
        titulo = _corto(o["titulo"], 70)
        while True:
            cuerpo = "\n".join([
                titular_emoji(_titular_plano(o)),
                titulo,
                "❌ Antes: %s" % euros(precio_antes(o)),
                "✅ Ahora: %s (-%d%%)" % (euros(o["precio"]), o["descuento"]),
                "⭐ %.1f/5 · %d reseñas" % (o["rating"], o["resenas"]),
                "⏳ ¡Rápido, hasta agotar existencias!",
                "👉 " + link,
                "Enlace afiliado. El precio puede cambiar.",
            ])
            if len(cuerpo) - len(link) + 23 <= 265 or len(titulo) <= 20:
                return cuerpo
            titulo = _corto(titulo, len(titulo) - 10)
    return "\n".join([                  # Threads, Facebook, Bluesky...: algo más largo
        titular_emoji(_titular_plano(o)),
        "",
        _corto(o["titulo"], 90),
        "",
        "❌ Antes: %s" % euros(precio_antes(o)),
        "✅ Ahora: %s (-%d%%)" % (euros(o["precio"]), o["descuento"]),
        "",
        "⭐ %.1f/5 · %d reseñas" % (o["rating"], o["resenas"]),
        "🏪 Vendido por %s" % o["vendedor"],
        "",
        "⏳ ¡Rápido, hasta agotar existencias!",
        "👉 " + link,
        "",
        "Enlace afiliado. El precio puede cambiar.",
    ])


def enviar_buffer(o, e, ahora, solo_registro):
    if not BUFFER_REDES or not BUFFER_KEY:
        return
    canales = buffer_canales(e, ahora)
    dia = e["dia"].setdefault("buffer", {})
    for red in BUFFER_REDES:
        if o["descuento"] < BUFFER_MIN_DESCUENTO:
            continue
        if o.get("score", 100) < BUFFER_MIN_NOTA:
            print("Buffer: no se envía a %s (nota %.0f, mínimo %d)." % (red, o["score"], BUFFER_MIN_NOTA))
            continue
        if dia.get(red, 0) >= BUFFER_MAX_DIA:
            print("Buffer: tope diario de %s alcanzado." % red)
            continue
        texto = texto_red(o, red)
        for ch in canales.get(red) or []:
            if solo_registro:
                print("\n===== BUFFER (solo registro, no se envía) · %s · %s =====\n%s\n=====\n" % (red, ch["nombre"], texto))
                continue
            try:
                try:
                    buffer_crear_post(ch["id"], texto, o.get("imagen"))
                except Exception as err:
                    if not o.get("imagen"):
                        raise
                    print("Buffer: falló con imagen (%s); se reintenta solo con texto." % err)
                    buffer_crear_post(ch["id"], texto, None)
                dia[red] = dia.get(red, 0) + 1
                print("Buffer: enviado a %s (%s)." % (red, ch["nombre"]))
            except Exception as err:
                print("ERROR al enviar a Buffer (%s): %s" % (red, err))
                e.get("buffer", {}).pop("fecha", None)     # por si el canal ha cambiado: se vuelve a consultar


def revalidar(asin, mejores=frozenset()):
    prods = keepa_productos([asin])
    if not prods:
        return None
    vend = keepa_vendedores(ids_vendedores(prods))
    o, _ = evaluar(prods[0], vend, mejores)
    return o


def ordenar_cola(cola, e):
    """Ordena la cola: mejor nota primero, con rotación de categorías y desempates."""
    recientes = (e.get("ultimas_cats") or [])[-ROT_VENTANA:]
    ultimas2 = recientes[-2:]

    def clave(x):
        s, c = x["score"], x.get("categoria") or ""
        bloqueada = False
        if ROTACION and c and s < ROT_SALTA:
            s = s - ROT_PENAL * recientes.count(c) + (ROT_BONUS_NUEVA if c not in recientes else 0)
            bloqueada = len(ultimas2) == 2 and ultimas2[0] == ultimas2[1] == c
        rango = x.get("rango") or 10 ** 9
        return (not bloqueada, s, x["descuento"], -rango, (x.get("puntos") or {}).get("marca", 0),
                x.get("confianza", 1), -x.get("precio", 0))
    cola.sort(key=clave, reverse=True)


def publicar(e, ahora, prueba):
    local = ahora.astimezone(ZONA)
    if not (HORA_INICIO <= local.hour < HORA_FIN):
        print("Fuera de horario de publicación.")
        return
    fecha = local.strftime("%Y-%m-%d")
    if e["dia"]["fecha"] != fecha:
        e["dia"] = {"fecha": fecha, "n": 0, "marcas": []}
    if e["dia"]["n"] >= MAX_POSTS_DIA:
        print("Tope diario alcanzado.")
        return
    if e["ultimo_post"] and minutos_desde(e["ultimo_post"], ahora) < MIN_MINUTOS_ENTRE_POSTS:
        print("Aún es pronto para el siguiente post.")
        return

    e["cola"] = [o for o in e["cola"]
                 if minutos_desde(o["añadido"], ahora) < CADUCA_COLA_HORAS * 60
                 and "puntos" in o]                     # se descartan los de la puntuación antigua
    marcas_hoy = e["dia"].setdefault("marcas", [])
    for _ in range(3):
        if not e["cola"]:
            print("Cola vacía: nada que publicar.")
            return
        ordenar_cola(e["cola"], e)
        if _ == 0:
            for x in e["cola"][:5]:
                print("   cola: %s  nota=%.0f  %s  -%d%%  %s" % (
                    x["asin"], x["score"], x.get("categoria") or "?", x["descuento"], x["titulo"][:35]))
        elegibles = [x for x in e["cola"]
                     if not x.get("marca") or marcas_hoy.count(x["marca"]) < MAX_POSTS_MARCA_DIA]
        if not elegibles:
            print("Los productos de la cola son de marcas ya publicadas hoy: espero.")
            return
        viejo = elegibles[0]
        o = revalidar(viejo["asin"], set((e.get("mejores") or {}).get("asins", [])))
        if not o:
            print("Descartado (el precio ya no es chollo): %s" % viejo["asin"])
            e["cola"].remove(viejo)
            continue
        texto = construir_post(o)
        if prueba:
            print("\n===== MODO PRUEBA: este post se habría publicado =====\n%s\n=====\n" % texto)
            print("Comprobación del enlace: empieza por /dp/%s?tag= y el identificador tiene %d caracteres y acaba en %s"
                  % (o["asin"], len(TAG), TAG[-3:]))
            if os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch" and TG_TOKEN and TG_CHAT:
                try:  # solo en ejecuciones manuales: comprueba que Telegram funciona
                    telegram_enviar(o, "🧪 <b>MENSAJE DE PRUEBA</b> (no es una oferta real, puedes borrarlo)\n\n" + texto)
                    print("Enviado un mensaje de prueba al canal de Telegram.")
                except Exception as err:
                    print("ERROR al enviar a Telegram:", err)
            try:
                enviar_buffer(o, e, ahora, solo_registro=True)
            except Exception as err:
                print("ERROR en Buffer:", err)
            return
        telegram_enviar(o, texto)
        e["cola"].remove(viejo)
        if o.get("marca"):
            marcas_hoy.append(o["marca"])
        cats = e.setdefault("ultimas_cats", [])
        cats.append(o.get("categoria") or "")
        del cats[:-ROT_VENTANA]
        e["publicados"][o["asin"]] = ahora.isoformat()
        e["ultimo_post"] = ahora.isoformat()
        e["dia"]["n"] += 1
        print("Publicado: %s (-%d%%) nota=%.0f %s · %s" % (
            o["asin"], o["descuento"], o["score"], etiqueta(o["score"]), o.get("categoria") or "?"))
        try:
            enviar_buffer(o, e, ahora, solo_registro=not BUFFER_PUBLICAR)
        except Exception as err:
            print("ERROR en Buffer:", err)
        return


def main():
    ahora = datetime.now(timezone.utc)
    prueba = os.environ.get("MODO_PRUEBA", "1") != "0"
    forzar = os.environ.get("FORZAR_SCAN") == "1"
    faltan = [n for n, v in (("KEEPA_KEY", KEEPA_KEY), ("AMAZON_TAG", TAG)) if not v]
    if not prueba:
        faltan += [n for n, v in (("TELEGRAM_TOKEN", TG_TOKEN), ("TELEGRAM_CHAT", TG_CHAT)) if not v]
    if faltan:
        raise SystemExit("Faltan estos secretos en GitHub: " + ", ".join(faltan))

    if not re.fullmatch(r"[A-Za-z0-9_]+(-[A-Za-z0-9_]+)*-\d{2}", TAG):
        raise SystemExit("AMAZON_TAG no tiene el formato correcto. Debe ser solo tu identificador, "
                         "por ejemplo micuenta-21 (sin 'tag=', sin '?' y sin espacios).")
    print("Modo:", "PRUEBA (no publica)" if prueba else "REAL")
    e = cargar()
    e["publicados"] = {a: f for a, f in e["publicados"].items()
                       if minutos_desde(f, ahora) < 30 * 24 * 60}
    try:
        hora = ahora.astimezone(ZONA).hour
        de_dia = BUSQUEDA_INICIO <= hora < BUSQUEDA_FIN   # fuera de este horario no se busca
        toca = forzar or (de_dia and (not e["ultimo_scan"]
                or minutos_desde(e["ultimo_scan"], ahora) >= intervalo_busqueda(e) - 10))
        if toca:
            try:
                escanear(e, ahora)
            except Exception as err:
                print("ERROR en la búsqueda:", err)
        else:
            print("No toca buscar ahora (horario o intervalo).")
        if BUFFER_KEY and BUFFER_REDES:
            try:
                buffer_canales(e, ahora)           # comprueba la clave y los canales (solo lectura)
            except Exception as err:
                print("ERROR al consultar los canales de Buffer:", err)
        try:
            if de_dia or forzar:
                escanear_flash(e, ahora, forzar)
            publicar_flash(e, ahora, prueba)
        except Exception as err:
            print("ERROR en ofertas flash:", err)
        publicar(e, ahora, prueba)
    finally:
        if _TOKENS["n"] is not None:
            e["tokens_keepa"] = _TOKENS["n"]
        guardar(e)


if __name__ == "__main__":
    main()
