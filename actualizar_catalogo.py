import os
import re
import io
import math
import base64
import unicodedata
import json
import requests
import pandas as pd

# ---------- CONFIG ----------
API_KEY = os.environ["SUPABASE_KEY"]
API_URL = "https://syylbuvjuekkanxynpps.supabase.co/rest/v1/productos"

# Precio = costo (precio x3 de Belle, con el dolar del dia) + margen fijo
MARGEN_PERFUME = 20000
MARGEN_KIT = 15000
MARGEN_KIDS = 15000         # perfumes de ninos (ej. LATTAFA - Kids ...)
MARGEN_TUBBEES = 12000
MARGEN_NO_PERFUME = 12000   # body splash, body mist, body lotion, cremas, etc.

NO_PERFUME_RE = re.compile(r"body\s*(splash|mist|lotion|cream|wash)|crema|desodorante|shower\s*gel|gel\s*de\s*ducha|locion\s*corporal|loci\u00f3n\s*corporal", re.IGNORECASE)
KIT_RE = re.compile(r"\bkit\b", re.IGNORECASE)
KIDS_RE = re.compile(r"\bkids?\b", re.IGNORECASE)

CAT_MAP = {
    "arabes": "arabes",
    "internacionales": "internacional",
    "accesorios": "accesorios",
}

# ---------- 1. DESCARGAR DATOS ----------
headers = {
    "apikey": API_KEY,
    "Authorization": f"Bearer {API_KEY}",
    "Range-Unit": "items",
    "Range": "0-9999",
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36",
    "Origin": "https://zenparfums.com",
    "Referer": "https://zenparfums.com/",
}
params = {"select": "id,empresa,nombre,stock_actual,cat_catalogo,precio_may_ars,precio_med_ars,precio_min_ars,precio_ml,imagen_url,notas,acordes,activo,etiqueta,descripcion,ml,oculto,costo_ind,costo_log,gan_usd_may,gan_usd_med,kit_componentes,agregados"}

print("Descargando productos...")
response = requests.get(API_URL, headers=headers, params=params, timeout=30)
print("Status:", response.status_code)
print("Primeros 500 chars:", response.text[:500])
if response.status_code != 200:
    print("Error:", response.status_code, response.text)
    exit(1)

productos_belle_raw = response.json()
df = pd.DataFrame(productos_belle_raw)
print(f"Productos descargados: {len(df)}")

# Catalogo completo por id, sin filtrar: los KITs necesitan poder mirar su componente
# aunque ese perfume este oculto o en otra categoria.
PRODUCTOS_BELLE = {}
for _p in productos_belle_raw:
    try:
        PRODUCTOS_BELLE[int(_p["id"])] = _p
    except (KeyError, TypeError, ValueError):
        pass

# Cotizacion del dolar que usa Belle para calcular sus precios
COTIZ = 0.0
try:
    rc = requests.get(API_URL.replace("/productos", "/configuracion"), headers=headers,
                      params={"select": "clave,valor", "clave": "eq.cotizacion_usd"})
    if rc.status_code == 200 and rc.json():
        COTIZ = float(rc.json()[0]["valor"])
except Exception as e:
    print("No se pudo leer la cotizacion:", e)
print(f"Cotizacion Belle: {COTIZ or 'no disponible (se usa precio_med_ars guardado)'}")

# ---------- 1b. DESCARGAR FICHAS TÉCNICAS ----------
FICHAS_TABLE_CANDIDATES = ["fichas_perfume", "fichas_perfumes", "fichas_tecnicas", "fichas", "ficha_producto", "fichas_productos", "producto_fichas"]
fichas_json = []
fichas_tabla_usada = None
for tabla in FICHAS_TABLE_CANDIDATES:
    url_fichas = f"https://syylbuvjuekkanxynpps.supabase.co/rest/v1/{tabla}"
    r = requests.get(url_fichas, headers=headers, params={"select": "*"})
    if r.status_code == 200:
        data = r.json()
        if isinstance(data, list) and len(data) > 0 and "nombre_completo" in data[0]:
            fichas_json = data
            fichas_tabla_usada = tabla
            break

if fichas_tabla_usada:
    print(f"Fichas técnicas descargadas de tabla '{fichas_tabla_usada}': {len(fichas_json)}")
else:
    print("ADVERTENCIA: no se encontró tabla de fichas técnicas. Probadas:", FICHAS_TABLE_CANDIDATES)
    print("Si el nombre real es otro, agregalo a FICHAS_TABLE_CANDIDATES en este script.")

FICHA_CAMPOS = [
    "nombre_completo", "marca", "anno", "concentracion", "genero", "familia_olfativa",
    "inspirado_en", "notas_salida", "notas_corazon", "notas_fondo", "descripcion",
    "momento_dia", "estacion", "ocasion", "clima", "proyeccion", "duracion", "estela",
    "color_liquido", "perfil_usuario", "rango_edad_min", "rango_edad_max",
    "estilo_descripcion", "inspirado_en_imagen_url", "inspirado_en_nombre", "inspiraciones",
]

fichas_registros = []
for f in fichas_json:
    if f.get("activo") is False:
        continue
    fichas_registros.append({k: f.get(k) for k in FICHA_CAMPOS if f.get(k) not in (None, "")})

print(f"Fichas activas a publicar: {len(fichas_registros)}")

# ---------- 2. FILTRAR ----------
df = df[df["activo"] == True].copy()
if "oculto" in df.columns:
    df = df[(df["oculto"].isna()) | (df["oculto"] == False)]

CATEGORIAS_PERMITIDAS = ["arabes", "internacionales"]
df = df[df["cat_catalogo"].astype(str).str.strip().isin(CATEGORIAS_PERMITIDAS)]
print(f"Productos tras filtrar por categoría {CATEGORIAS_PERMITIDAS}: {len(df)}")

def _num(v):
    try:
        v = float(v)
        return 0.0 if pd.isna(v) else v
    except Exception:
        return 0.0

def calcular_costo(row):
    """Precio x3 de Belle, calculado igual que su web (calcP) con el dolar del dia."""
    ci, cl = _num(row.get("costo_ind")), _num(row.get("costo_log"))
    ct = math.ceil(ci + cl) if ci > 0 else 0
    gm, ge = _num(row.get("gan_usd_may")), _num(row.get("gan_usd_med"))
    if COTIZ > 0 and (ct > 0 or ge > 0):
        return int(math.ceil((ct + gm + ge) * COTIZ / 100) * 100)
    return int(_num(row.get("precio_med_ars")))

def margen_para(row):
    nombre = str(row.get("nombre", ""))
    if str(row.get("empresa", "")).strip().upper() == "TUBBEES":
        return MARGEN_TUBBEES
    if KIDS_RE.search(nombre):
        return MARGEN_KIDS
    if KIT_RE.search(nombre):
        return MARGEN_KIT
    if NO_PERFUME_RE.search(nombre):
        return MARGEN_NO_PERFUME
    return MARGEN_PERFUME

def calcular_precio(row):
    costo = calcular_costo(row)
    if not costo:
        return 0
    return int(round((costo + margen_para(row)) / 100) * 100)

def calcular_stock(row):
    st = row.get("stock_actual")
    if pd.isna(st) or st <= 0:
        return "out"
    etiqueta = row.get("etiqueta")
    if st <= 2 and (pd.isna(etiqueta) or not str(etiqueta).strip()):
        return "low"
    return "ok"

def genero_map(g):
    g = str(g or "").strip()
    if "♀" in g:   # cubre ♀ y ♀️ (con variation selector U+FE0F)
        return "mujer"
    if "♂" in g:   # cubre ♂ y ♂️
        return "hombre"
    if g.lower() in ("f", "femenino"):
        return "mujer"
    if g.lower() in ("m", "masculino"):
        return "hombre"
    return "unisex"

NOTA_KEYS = ["descripcion", "descripcion_olfativa", "descripcion_olf", "notas",
             "notas_olfativas", "notas_olf", "notes", "notes_olfativas"]
NOTA_PLACEHOLDERS = {"nan", "none", "null", "n/a", "na", "undefined",
                     "sin datos", "sin notas", "no data"}

def nombre_corto(nombre):
    """'ARMAF - Odyssey Mandarin Sky For Men | EDP' -> 'Odyssey Mandarin Sky For Men'"""
    s = nombre.split("-", 1)[1] if "-" in nombre else nombre
    s = s.split("|")[0]
    return re.sub(r"\s+", " ", s).strip()

def extras_de(kit_row):
    """Los 'agregados' de Belle, cargados a mano: 'Gel de ducha - 100 ml' -> 'Gel de ducha 100ml'."""
    out = []
    for x in (kit_row.get("agregados") or []):
        x = re.sub(r"\s*-\s*(?=\d)", " ", str(x).strip())
        x = re.sub(r"(\d)\s*ml\b", r"\1ml", x, flags=re.IGNORECASE)
        x = re.sub(r"\s+", " ", x).strip()
        if x:
            out.append(x)
    return out

def texto_notas(row):
    """Primer campo con texto util entre los alias de descripcion/notas de Belle."""
    for key in NOTA_KEYS:
        val = row.get(key)
        if val is None:
            continue
        try:
            if pd.isna(val):
                continue
        except (TypeError, ValueError):
            pass
        texto = str(val).strip()
        if texto and texto.lower() not in NOTA_PLACEHOLDERS:
            return texto
    return ""

def parsear_notas(desc):
    if desc is None:
        return "—"
    if pd.isna(desc):
        return "—"

    text = str(desc).strip()
    if not text:
        return "—"

    placeholders = {"nan", "none", "null", "n/a", "na", "undefined", "sin datos", "sin notas", "no data"}
    if text.lower() in placeholders:
        return "—"

    text = re.sub(r"\s+", " ", text).strip()

    # Intento 1: detectar etiquetas tipo "Salida: ...", "Corazón: ...", "Fondo: ..."
    matches = list(re.finditer(
        r"(?:^|[.;\n])\s*(?:notas?\s+de\s+)?(salida|coraz[oó]n|fondo|base)\b\s*[:\-–/]*\s*([^.;\n]+)",
        text,
        re.IGNORECASE,
    ))

    if matches:
        partes = []
        label_map = {
            "salida": "Salida",
            "coraz\u00f3n": "Coraz\u00f3n",
            "corazon": "Coraz\u00f3n",
            "fondo": "Fondo",
            "base": "Fondo",
        }
        for m in matches:
            label = m.group(1).strip().lower()
            value = re.sub(r"\s+", " ", m.group(2)).strip(" .:-")
            if value:
                partes.append(label_map.get(label, label.title()) + " " + value)
        if partes:
            return " · ".join(partes)

    # Intento 2: si no hay etiquetas, devolver el texto limpio si parece ser una descripción de notas
    cleaned = re.sub(r"\s+", " ", text).strip(" .;:-")
    if cleaned and len(cleaned) < 400:
        return cleaned

    return "—"

def fmt_precio(p):
    if not p:
        return "—"
    return "$" + f"{p:,}".replace(",", ".")

registros = []
for _, row in df.iterrows():
    raw_id = row.get("id")
    try:
        pid = int(raw_id) if pd.notna(raw_id) else None
    except Exception:
        pid = None
    if pid is None:
        print(f"ADVERTENCIA: producto sin id de Supabase, se omite: {row.get('nombre')}")
        continue

    ml = row.get("ml")
    try:
        ml = int(ml) if pd.notna(ml) else None
    except Exception:
        ml = None
    size = f"{ml}ml" if ml else ""

    precio = calcular_precio(row)

    nota_texto = texto_notas(row)

    registros.append({
        "id": pid,
        "b": str(row.get("empresa", "")).strip(),
        "n": str(row.get("nombre", "")).strip(),
        "s": size,
        "p": precio,
        "c": CAT_MAP.get(str(row.get("cat_catalogo", "")).strip(), str(row.get("cat_catalogo", "")).strip()),
        "g": genero_map(row.get("genero")),
        "st": calcular_stock(row),
        "i": str(row.get("imagen_url", "") or ""),
        "nt": parsear_notas(nota_texto),
        "p1": fmt_precio(precio),
    })

registros.sort(key=lambda r: r["id"])

print(f"Productos activos: {len(registros)}")

# ---------- 3. DETECTAR NOVEDADES vs PRODUCTS.JSON ANTERIOR ----------
# Compara la versión anterior (si existe) contra la nueva y arma novedades.json
# con dos listas: "nuevos" (ids que no estaban) y "restock" (los que estaban
# sin stock y ahora tienen).
os.makedirs("data", exist_ok=True)
prev_path = "data/products.json"
prev_by_id = {}
if os.path.exists(prev_path):
    try:
        with open(prev_path, "r", encoding="utf-8") as f:
            prev_data = json.load(f)
        prev_by_id = {p["id"]: p for p in prev_data if "id" in p}
    except Exception as e:
        print(f"No se pudo leer products.json anterior para comparar novedades: {e}")

from datetime import date
HOY = date.today().isoformat()

# Cargar novedades anteriores para preservar fechas ya registradas
novedades_path = "data/novedades.json"
prev_nuevos_fechas = {}
prev_restock_fechas = {}
if os.path.exists(novedades_path):
    try:
        with open(novedades_path, "r", encoding="utf-8") as f:
            prev_nov = json.load(f)
        for item in prev_nov.get("nuevos", []):
            if isinstance(item, dict):
                prev_nuevos_fechas[item["id"]] = item["fecha"]
        for item in prev_nov.get("restock", []):
            if isinstance(item, dict):
                prev_restock_fechas[item["id"]] = item["fecha"]
    except Exception:
        pass

DIAS_NOVEDAD = 5
from datetime import date as _date

def _dentro_ventana(fechas_dict, pid):
    try:
        return (_date.today() - _date.fromisoformat(fechas_dict[pid])).days <= DIAS_NOVEDAD
    except Exception:
        return False

nuevos_items = []
restock_items = []
for r in registros:
    pid = r["id"]
    prev = prev_by_id.get(pid)
    if prev is None:
        nuevos_items.append({"id": pid, "fecha": prev_nuevos_fechas.get(pid, HOY)})
    else:
        if pid in prev_nuevos_fechas:
            if _dentro_ventana(prev_nuevos_fechas, pid):
                nuevos_items.append({"id": pid, "fecha": prev_nuevos_fechas[pid]})
                continue
        if prev.get("st") == "out" and r.get("st") in ("ok", "low"):
            restock_items.append({"id": pid, "fecha": HOY})
        elif pid in prev_restock_fechas and _dentro_ventana(prev_restock_fechas, pid):
            restock_items.append({"id": pid, "fecha": prev_restock_fechas[pid]})

novedades = {"nuevos": nuevos_items, "restock": restock_items}
with open(novedades_path, "w", encoding="utf-8") as f:
    json.dump(novedades, f, ensure_ascii=False, indent=2)
print(f"Novedades detectadas: {len(nuevos_items)} nuevos, {len(restock_items)} restock")

# ---------- 3b. LOGOS DE MARCAS (tabla "marcas" de Belle) ----------
# Baja los logos (guardados como base64 en Supabase), los achica a 128px webp
# y los guarda en img/marcas/. data/marcas.json lista solo las marcas del catalogo.
def _norm_marca(s):
    s = unicodedata.normalize("NFD", str(s or "").upper())
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Mn")
    return re.sub(r"[^A-Z0-9]", "", s)

marcas_json = []
try:
    from PIL import Image
    rm = requests.get(API_URL.replace("/productos", "/marcas"), headers=headers,
                      params={"select": "nombre,logo,activo,orden"})
    if rm.status_code == 200:
        logos = {}
        for m in rm.json():
            if m.get("activo") is False or not m.get("logo"):
                continue
            if "BELLE" in _norm_marca(m.get("nombre")):  # nunca mostrar la marca de la distribuidora
                continue
            logos[_norm_marca(m.get("nombre"))] = m["logo"]
        os.makedirs("img/marcas", exist_ok=True)
        conteo = {}
        for r in registros:
            if r["c"] == "accesorios" or not r["b"]:
                continue
            conteo[r["b"]] = conteo.get(r["b"], 0) + 1
        for marca in sorted(conteo):
            raw = logos.get(_norm_marca(marca))
            if not raw:
                continue
            try:
                b64 = raw.split(",", 1)[1] if raw.startswith("data:") else raw
                img = Image.open(io.BytesIO(base64.b64decode(b64))).convert("RGBA")
                img.thumbnail((128, 128), Image.LANCZOS)
                lienzo = Image.new("RGBA", (128, 128), (0, 0, 0, 0))
                lienzo.paste(img, ((128 - img.width) // 2, (128 - img.height) // 2), img)
                slug = re.sub(r"[^a-z0-9]+", "-", _norm_marca(marca).lower()) or "marca"
                ruta = f"img/marcas/{slug}.webp"
                buf = io.BytesIO()
                lienzo.save(buf, "WEBP", quality=82, method=6)
                nuevo = buf.getvalue()
                if not (os.path.exists(ruta) and open(ruta, "rb").read() == nuevo):
                    with open(ruta, "wb") as f:
                        f.write(nuevo)
                marcas_json.append({"b": marca, "logo": ruta, "n": conteo[marca]})
            except Exception as e:
                print(f"Logo con error ({marca}): {e}")
        print(f"Logos de marcas: {len(marcas_json)} de {len(conteo)} marcas")
    else:
        print("No se pudo leer la tabla marcas:", rm.status_code)
except Exception as e:
    print("Logos de marcas omitidos:", e)

if marcas_json:
    with open("data/marcas.json", "w", encoding="utf-8") as f:
        json.dump(marcas_json, f, ensure_ascii=False, indent=1)

# ---------- 4. GUARDIA ANTI-BLOQUEO ----------
MIN_PRODUCTOS = 200
if len(registros) < MIN_PRODUCTOS:
    print(f"ERROR: solo se recibieron {len(registros)} productos (mínimo esperado: {MIN_PRODUCTOS}).")
    print("Posible bloqueo de IP o problema de conexión. Los JSONs existentes NO fueron modificados.")
    exit(1)
if len(fichas_registros) < 100:
    print(f"AVISO: no se encontraron fichas ({len(fichas_registros)}). Se mantiene fichas.json existente sin modificar.")
    fichas_registros = None  # señal para no sobrescribir

# ---------- 5. MIGRAR FOTOS NUEVAS A SUPABASE PROPIO ----------
MY_URL = os.environ.get("MY_SUPABASE_URL", "")
MY_KEY = os.environ.get("MY_SUPABASE_SERVICE_KEY", "")
BELLE_HOST = "syylbuvjuekkanxynpps.supabase.co"
BUCKET = "productos"

if MY_URL and MY_KEY:
    fotos_migradas = 0
    for r in registros:
        url = r.get("i", "")
        if not url or BELLE_HOST not in url:
            continue
        fname = url.split("/")[-1]
        new_url = f"{MY_URL}/storage/v1/object/public/{BUCKET}/{fname}"
        # Verificar si ya existe
        try:
            check = requests.head(new_url, timeout=5)
            if check.status_code == 200:
                r["i"] = new_url
                continue
        except Exception:
            pass
        # Descargar y subir
        try:
            img = requests.get(url, timeout=15)
            if img.status_code != 200:
                continue
            ct = img.headers.get("content-type", "image/jpeg")
            up = requests.post(
                f"{MY_URL}/storage/v1/object/{BUCKET}/{fname}",
                headers={"apikey": MY_KEY, "Authorization": f"Bearer {MY_KEY}", "Content-Type": ct},
                data=img.content, timeout=20
            )
            if up.status_code in (200, 201):
                r["i"] = new_url
                fotos_migradas += 1
        except Exception as e:
            print(f"  Error migrando foto {fname}: {e}")
    if fotos_migradas:
        print(f"Fotos nuevas migradas a Supabase propio: {fotos_migradas}")
else:
    print("AVISO: MY_SUPABASE_URL/MY_SUPABASE_SERVICE_KEY no configurados, fotos no migradas.")

# ---------- 6. ENRIQUECER GÉNERO DESDE FICHAS ----------
# Belle manda género como símbolo (♀/♂) pero en la práctica manda "unisex" para todo.
# Las fichas tienen el género correcto en texto: Masculino/Femenino/Unisex.
# Usamos las fichas (nuevas o las del archivo existente) para corregir el campo g.
def _genero_de_ficha(g):
    if not g: return None
    g = str(g).lower()
    if "masculino" in g: return "hombre"
    if "femenino" in g: return "mujer"
    if "unisex" in g: return "unisex"
    return None

fichas_fuente = fichas_registros if fichas_registros else []
if not fichas_fuente:
    try:
        with open("data/fichas.json", encoding="utf-8") as _fj:
            fichas_fuente = json.load(_fj)
    except Exception:
        pass

ficha_genero_map = {fi["nombre_completo"]: _genero_de_ficha(fi.get("genero")) for fi in fichas_fuente if fi.get("nombre_completo")}
genero_enriquecidos = 0
for r in registros:
    g_ficha = ficha_genero_map.get(r.get("n"))
    if g_ficha and r.get("g") != g_ficha:
        r["g"] = g_ficha
        genero_enriquecidos += 1
if genero_enriquecidos:
    print(f"Géneros actualizados desde fichas: {genero_enriquecidos}")

# ---------- 6b. ENRIQUECER NOTAS (Salida/Corazón/Fondo) DESDE FICHAS ----------
# Para perfumes sin estructura de pirámide, reconstruir nt desde fichas.
# KITs se excluyen — no tienen pirámide olfativa.
def _tiene_piramide(nt):
    if not nt or nt == "—": return False
    return any(k in nt for k in ["alida", "orazón", "orazon", "ondo"])

ficha_notas_map = {fi["nombre_completo"]: fi for fi in fichas_fuente if fi.get("nombre_completo")}
notas_enriquecidas = 0
for r in registros:
    if _tiene_piramide(r.get("nt")): continue
    if KIT_RE.search(r.get("n", "")): continue
    fi = ficha_notas_map.get(r.get("n"))
    if not fi or not fi.get("notas_salida"): continue
    partes = []
    if fi.get("notas_salida"):   partes.append("Salida: " + fi["notas_salida"])
    if fi.get("notas_corazon"):  partes.append("Notas de corazón: " + fi["notas_corazon"])
    if fi.get("notas_fondo"):    partes.append("Notas de fondo: " + fi["notas_fondo"])
    if partes:
        r["nt"] = " ".join(partes)
        notas_enriquecidas += 1
if notas_enriquecidas:
    print(f"Notas estructuradas desde fichas: {notas_enriquecidas}")

# ---------- 6b2. KITS MULTIPERFUME CON FICHA PROPIA: LISTAR QUE PERFUMES TRAEN ----------
# Estos cuatro tenian la lista de perfumes cargada dentro de notas_salida en la ficha,
# asi que salia disfrazada de piramide olfativa. Se limpio la ficha y la lista se arma
# aca, en el campo "ki". El ml sale del kit, no del componente: el Badee 4x25 trae
# miniaturas de 25ml pero sus componentes son los frascos de 100ml.
# La lista se arma para cualquier kit de 2 o mas componentes. Estos cuatro ademas
# traian la lista metida en notas_salida, asi que hay que limpiarles las notas.
KITS_NOTAS_SUCIAS = [2098, 2104, 2178, 2179]

multi_listados = 0
for r in registros:
    kit_row = PRODUCTOS_BELLE.get(r["id"], {})
    if len(kit_row.get("kit_componentes") or []) < 2:
        continue
    ml_kit = kit_row.get("ml")
    partes = []
    for cid in (kit_row.get("kit_componentes") or []):
        comp = PRODUCTOS_BELLE.get(cid)
        if not comp:
            continue
        corto = nombre_corto(str(comp.get("nombre", "")))
        try:
            partes.append(f"{corto} {int(ml_kit)}ml" if ml_kit else corto)
        except (TypeError, ValueError):
            partes.append(corto)
    partes += extras_de(kit_row)
    if len(partes) > 1:
        r["ki"] = "El set incluye: " + " · ".join(partes)
        if r["id"] in KITS_NOTAS_SUCIAS:
            # Belle manda la misma lista en "notas", y el front la pinta como piramide
            # olfativa. Ya quedo en "ki", asi que se limpia para no duplicarla disfrazada.
            r["nt"] = "—"
        multi_listados += 1
if multi_listados:
    print(f"KITs multiperfume con lista de contenido: {multi_listados}")

# ---------- 6c. KITS DE UN SOLO PERFUME: HEREDAR LA DESCRIPCION DEL COMPONENTE ----------
# Belle deja descripcion/notas vacias en los kits y resuelve kit_componentes para mostrar
# la ficha del perfume que traen. Hacemos lo mismo: si el kit trae un solo componente,
# hereda sus notas y queda apuntado a su ficha (campo "fn", que usan el front y las
# paginas estaticas cuando el nombre del kit no matchea ninguna ficha).
# Los kits multiperfume (Pride Box, discovery sets) se dejan como estan: una sola ficha
# de los 4 o 5 perfumes que traen seria enganosa.
kits_heredados = 0
for r in registros:
    comps = PRODUCTOS_BELLE.get(r["id"], {}).get("kit_componentes") or []
    if len(comps) != 1:
        continue
    try:
        comp = PRODUCTOS_BELLE.get(int(comps[0]))
    except (TypeError, ValueError):
        comp = None
    if not comp:
        continue
    nombre_comp = str(comp.get("nombre", "")).strip()
    if not nombre_comp or nombre_comp == r.get("n"):
        continue

    fi_comp = ficha_notas_map.get(nombre_comp)
    heredo = False
    # Solo rellenamos kits vacios: si Belle ya le cargo texto propio al kit
    # (p.ej. "El set incluye: ...") se respeta y no se pisa.
    if r.get("nt") in (None, "", "—"):
        partes = []
        if fi_comp and fi_comp.get("notas_salida"):
            partes.append("Salida: " + fi_comp["notas_salida"])
            if fi_comp.get("notas_corazon"):
                partes.append("Notas de corazón: " + fi_comp["notas_corazon"])
            if fi_comp.get("notas_fondo"):
                partes.append("Notas de fondo: " + fi_comp["notas_fondo"])
        if partes:
            r["nt"] = " ".join(partes)
            heredo = True
        else:
            nt_comp = parsear_notas(texto_notas(comp))
            if nt_comp != "—":
                r["nt"] = nt_comp
                heredo = True

    # "El set incluye: <perfume> <ml> · <extra> · <extra>", mismo formato que usan los
    # kits que Belle describe a mano. Sale de kit_componentes + agregados.
    kit_row = PRODUCTOS_BELLE.get(r["id"], {})
    extras = extras_de(kit_row)
    if extras:
        ml_comp = comp.get("ml") or kit_row.get("ml")
        corto = nombre_corto(nombre_comp)
        try:
            cabeza = f"{corto} {int(ml_comp)}ml" if ml_comp else corto
        except (TypeError, ValueError):
            cabeza = corto
        r["ki"] = "El set incluye: " + " · ".join([cabeza] + extras)
        heredo = True

    if fi_comp:
        r["fn"] = nombre_comp
        heredo = True
        # El paso 6 asigna el genero por el nombre del producto y el del kit no matchea
        # ninguna ficha; lo tomamos de la ficha del perfume que trae, asi el filtro del
        # catalogo coincide con lo que muestra la pagina. Si el kit tiene ficha propia
        # esa manda y no se pisa.
        if r.get("n") not in ficha_notas_map:
            g_comp = _genero_de_ficha(fi_comp.get("genero"))
            if g_comp:
                r["g"] = g_comp
    if heredo:
        kits_heredados += 1
if kits_heredados:
    print(f"KITs de un componente con descripción heredada: {kits_heredados}")

# ---------- 6d. KITS SIN COMPONENTES, SOLO CON EXTRAS ----------
# Belle no les carga kit_componentes porque el perfume del kit no existe suelto en el
# catalogo (p.ej. Rome Yum Yum). La cabeza de la linea sale del nombre del propio kit,
# sin la palabra KIT, y el resto de los agregados.
# Se pide "kit" en el nombre a proposito: hay productos normales con agregados
# (Mandora con decan, los dos Raghba con desodorante) que no son sets y no deberian
# decir "El set incluye".
kits_solo_extras = 0
for r in registros:
    if r.get("ki") or not re.search(r"\bkits?\b", str(r.get("n", "")), flags=re.IGNORECASE):
        continue
    kit_row = PRODUCTOS_BELLE.get(r["id"], {})
    if kit_row.get("kit_componentes"):
        continue
    extras = extras_de(kit_row)
    if not extras:
        continue
    corto = re.sub(r"\s*\bkits?\b\s*$", "", nombre_corto(str(r.get("n", ""))), flags=re.IGNORECASE).strip()
    if not corto:
        continue
    ml_kit = kit_row.get("ml")
    try:
        cabeza = f"{corto} {int(ml_kit)}ml" if ml_kit else corto
    except (TypeError, ValueError):
        cabeza = corto
    r["ki"] = "El set incluye: " + " · ".join([cabeza] + extras)
    kits_solo_extras += 1
if kits_solo_extras:
    print(f"KITs sin componentes con extras: {kits_solo_extras}")

# ---------- 6e. FICHAS GENERADAS PARA PRODUCTOS SIN FICHA PROPIA ----------
# La tabla fichas_perfume de Belle dejó de devolvernos filas (nov/2026). Para que
# los productos sin ficha no queden mudos, generamos una a partir de las notas +
# acordes que Belle sí sigue mandando por producto. Quedan marcadas "generada" y
# el front las rotula como estimadas. Si Belle vuelve a mandar la ficha real, esa
# gana (sólo generamos para nombres que no están en las fichas reales).
import ficha_auto

if fichas_registros is not None:
    fichas_base = [f for f in fichas_registros if not f.get("generada")]
else:
    # Belle no mandó fichas: partimos de las reales que ya hay en el archivo,
    # descartando las generadas de corridas anteriores para rehacerlas limpias.
    try:
        with open("data/fichas.json", encoding="utf-8") as _fj:
            fichas_base = [f for f in json.load(_fj) if not f.get("generada")]
    except Exception:
        fichas_base = []

nombres_con_ficha = {(f.get("nombre_completo") or "").strip() for f in fichas_base}
crudo_por_nombre = {}
for _p in productos_belle_raw:
    _nom = str(_p.get("nombre", "")).strip()
    if _nom:
        crudo_por_nombre[_nom] = _p

fichas_generadas = []
for r in registros:
    nombre = (r.get("n") or "").strip()
    # el kit de un componente ya hereda la ficha de su perfume (campo fn): no generar
    if not nombre or nombre in nombres_con_ficha or r.get("fn"):
        continue
    crudo = crudo_por_nombre.get(nombre, {})
    fg = ficha_auto.generar_ficha(nombre, r.get("b", ""), crudo.get("notas"), crudo.get("acordes"))
    if fg:
        fichas_generadas.append(fg)
        nombres_con_ficha.add(nombre)
        # Si la ficha generada partió la pirámide (notas que Belle mandaba planas),
        # reescribimos el campo "nt" del producto con los rótulos para que la
        # mini-pirámide de la tarjeta del catálogo coincida con la ficha.
        _niv = [("Salida", fg.get("notas_salida")),
                ("Corazón", fg.get("notas_corazon")),
                ("Fondo", fg.get("notas_fondo"))]
        _p = [f"{lab}: {val}" for lab, val in _niv if val]
        if len(_p) >= 2:
            r["nt"] = " · ".join(_p)

if fichas_generadas:
    print(f"Fichas generadas automáticamente (sin ficha propia): {len(fichas_generadas)}")

# Archivo final = fichas reales + generadas. Se escribe siempre que la base real
# tenga volumen razonable (guarda anti-vaciado: si Belle Y el archivo vinieron
# vacíos, no tocamos nada).
fichas_salida = fichas_base + fichas_generadas

# ---------- 6f. GÉNERO INVESTIGADO A MANO (fuente de verdad permanente) ----------
# Para productos donde ni Belle ni las fichas (reales o generadas) traen un género
# confiable, se investigó uno por uno en la web (Fragrantica, sitios de marca, etc.)
# y quedó cargado a mano en data/genero_manual.json, clave = id de Belle. Este paso
# se corre SIEMPRE, en cada corrida del cron, y pisa cualquier otro cálculo de género
# para esos ids — así nunca se pierde ni se vuelve a calcular mal. Para agregar o
# corregir un género, se edita ese archivo a mano; nunca lo reescribe este script.
GENERO_TXT = {"hombre": "Masculino", "mujer": "Femenino", "unisex": "Unisex"}
try:
    with open("data/genero_manual.json", encoding="utf-8") as _gm:
        genero_manual = json.load(_gm)
except FileNotFoundError:
    genero_manual = {}

_fichas_por_nombre_salida = {f.get("nombre_completo"): f for f in fichas_salida if f.get("nombre_completo")}
genero_manual_aplicados = 0
for r in registros:
    ov = genero_manual.get(str(r["id"]))
    if not ov:
        continue
    g = ov.get("g")
    if g not in GENERO_TXT:
        continue
    r["g"] = g
    fi_ov = _fichas_por_nombre_salida.get(r.get("n"))
    if fi_ov is not None:
        fi_ov["genero"] = GENERO_TXT[g]
    genero_manual_aplicados += 1
if genero_manual_aplicados:
    print(f"Géneros aplicados desde genero_manual.json: {genero_manual_aplicados}")

# ---------- 6f2. GÉNERO AUTOMÁTICO PARA PRODUCTOS NUEVOS ----------
# genero_map() manda "unisex" cuando no sabe, así que un producto nuevo sin ficha
# entra al catálogo como unisex sin que nada avise: un masculino recién cargado
# queda mezclado en el filtro de unisex hasta que alguien lo nota de casualidad.
# Este paso tapa ese agujero en cada corrida del cron, en dos intentos:
#   a) lee el género del propio nombre ("For Men", "Pour Femme", "Her", etc.);
#   b) si el nombre no dice nada, lo hereda del perfume base de la misma marca
#      cuando el producto nuevo es un flanker ("Khamrah Dukhan" <- "Khamrah").
# Lo que sigue sin resolver queda listado en data/genero_pendiente.json: esa es la
# cola de trabajo para investigar a mano y cargar en genero_manual.json, que es el
# que manda siempre. Este paso NUNCA pisa una ficha con género ni un override
# manual: sólo completa productos que, si no, se irían al default.
_RE_MUJER = re.compile(
    r"\b(for\s+women|pour\s+femme|femme|women|woman|for\s+her|her|"
    r"femenino|feminine|lady|ladies|elle)\b", re.IGNORECASE)
_RE_HOMBRE = re.compile(
    r"\b(for\s+men|pour\s+homme|homme|men|man|for\s+him|him|"
    r"masculino|masculine|uomo|lui)\b", re.IGNORECASE)

def _genero_por_nombre(nombre):
    """'ARMAF - Club De Nuit Intense Man | EDT' -> 'hombre'. None si el nombre no dice."""
    corto = nombre_corto(nombre)
    if _RE_MUJER.search(corto):   # primero mujer: "women"/"woman" nunca matchean \bmen\b
        return "mujer"
    if _RE_HOMBRE.search(corto):
        return "hombre"
    return None

def _tokens_nombre(nombre):
    limpio = re.sub(r"[^a-z0-9 ]", " ", nombre_corto(nombre).lower())
    return limpio.split()

# Qué productos YA tienen un género de fuente confiable (ficha real con género o
# el archivo manual). Las fichas generadas por ficha_auto no traen género: no cuentan.
_genero_confiable = {}
for r in registros:
    _rid = str(r["id"])
    _ov = genero_manual.get(_rid)
    if _ov and _ov.get("g") in GENERO_TXT:
        _genero_confiable[_rid] = r["g"]
        continue
    # ficha propia, o la del perfume que trae el kit (campo fn que dejó el paso 6c)
    _fi = _fichas_por_nombre_salida.get(r.get("n")) or _fichas_por_nombre_salida.get(r.get("fn"))
    _g_fi = _genero_de_ficha(_fi.get("genero")) if _fi else None
    if _g_fi:
        _genero_confiable[_rid] = _g_fi

# a) el nombre lo dice
_auto_por_nombre = 0
for r in registros:
    _rid = str(r["id"])
    if _rid in _genero_confiable:
        continue
    _g = _genero_por_nombre(r.get("n", ""))
    if _g:
        r["g"] = _g
        _genero_confiable[_rid] = _g
        _auto_por_nombre += 1

# b) flanker: "<base> <algo>" de la misma marca hereda el género del base
_bases_genero = []
for r in registros:
    _rid = str(r["id"])
    if _rid not in _genero_confiable:
        continue
    _tk = _tokens_nombre(r.get("n", ""))
    if _tk:
        _bases_genero.append((r.get("b", ""), _tk, _genero_confiable[_rid]))

_auto_por_flanker = 0
genero_pendiente = []
for r in registros:
    _rid = str(r["id"])
    if _rid in _genero_confiable:
        continue
    _tk = _tokens_nombre(r.get("n", ""))
    _mejor = None
    for _marca, _btk, _bg in _bases_genero:
        if _marca != r.get("b") or len(_btk) >= len(_tk):
            continue
        if _tk[:len(_btk)] != _btk:
            continue
        if _mejor is None or len(_btk) > len(_mejor[0]):
            _mejor = (_btk, _bg)
    if _mejor:
        r["g"] = _mejor[1]
        _auto_por_flanker += 1
        # Heredar es mejor que el default, pero se equivoca: "Khamrah Dukhan" hereda
        # el unisex de "Khamrah" y en realidad Fragrantica lo lista masculino. Por eso
        # el flanker igual queda en la cola marcado "a confirmar": si saliera de la
        # lista, el error quedaría silencioso y nadie volvería a mirarlo nunca.
        _origen, _g_sug = "heredado_del_base", _mejor[1]
    else:
        _origen, _g_sug = "sin_datos", None
    genero_pendiente.append({"id": r["id"], "n": r.get("n", ""), "b": r.get("b", ""),
                             "origen": _origen, "g_sugerido": _g_sug,
                             "g_en_catalogo": r.get("g")})

if _auto_por_nombre or _auto_por_flanker:
    print(f"Géneros deducidos automáticamente: {_auto_por_nombre} por nombre, "
          f"{_auto_por_flanker} heredados del perfume base")

genero_pendiente.sort(key=lambda x: x["id"])
with open("data/genero_pendiente.json", "w", encoding="utf-8") as _gp:
    json.dump(genero_pendiente, _gp, ensure_ascii=False, indent=2)
    _gp.write("\n")
if genero_pendiente:
    _sin = [p for p in genero_pendiente if p["origen"] == "sin_datos"]
    print(f"⚠️  GÉNERO A REVISAR: {len(genero_pendiente)} producto(s) "
          f"({len(_sin)} sin ningún dato, {len(genero_pendiente) - len(_sin)} heredados "
          f"a confirmar). Están en data/genero_pendiente.json — investigar en la web "
          f"y cargar en data/genero_manual.json, que es el que manda:")
    for _p in genero_pendiente[:20]:
        _nota = "sin datos" if _p["origen"] == "sin_datos" else f"heredado: {_p['g_sugerido']}"
        print(f"    {_p['id']}  {_p['n']}  [{_nota}, hoy va como {_p['g_en_catalogo']}]")
    if len(genero_pendiente) > 20:
        print(f"    ... y {len(genero_pendiente) - 20} más en el archivo")
else:
    print("Géneros: todos los productos tienen género de fuente confiable.")

# ---------- 6g. "INSPIRADO EN" INVESTIGADO A MANO (fuente de verdad permanente) ----------
# Las fichas generadas automáticamente (ficha_auto, sin ficha real de Belle) no traen
# "inspirado en" porque no hay forma de deducirlo de notas/acordes: hace falta saber
# qué perfume de diseñador/nicho está clonando cada producto, y eso se investigó uno
# por uno en la web (Fragrantica, Parfumo, foros de dupes) y quedó cargado a mano en
# data/inspirado_manual.json, clave = id de Belle. Igual que con genero_manual.json,
# este paso corre SIEMPRE y solo completa el campo si la ficha no trae ya un dato
# propio (real o cargado en una corrida anterior) — nunca pisa un "inspirado en" que
# ya esté cargado. Para agregar o corregir un dato, se edita ese archivo a mano; nunca
# lo reescribe este script.
try:
    with open("data/inspirado_manual.json", encoding="utf-8") as _im:
        inspirado_manual = json.load(_im)
except FileNotFoundError:
    inspirado_manual = {}

inspirado_manual_aplicados = 0
for r in registros:
    ov = inspirado_manual.get(str(r["id"]))
    if not ov:
        continue
    fi_ov = _fichas_por_nombre_salida.get(r.get("n"))
    if fi_ov is None:
        continue
    if fi_ov.get("inspirado_en") or fi_ov.get("inspirado_en_nombre"):
        continue
    fi_ov["inspirado_en"] = ov.get("inspirado_en", "")
    fi_ov["inspirado_en_nombre"] = ov.get("inspirado_en_nombre", "")
    fi_ov["inspiraciones"] = [{
        "texto": ov.get("inspirado_en", ""),
        "nombre": ov.get("inspirado_en_nombre", ""),
        "imagen_url": "",
    }]
    inspirado_manual_aplicados += 1
if inspirado_manual_aplicados:
    print(f"'Inspirado en' aplicados desde inspirado_manual.json: {inspirado_manual_aplicados}")

# ---------- 7. ESCRIBIR LOS JSON DE DATOS ----------
with open("data/products.json", "w", encoding="utf-8") as f:
    json.dump(registros, f, ensure_ascii=False, indent=2)

if len(fichas_base) >= 100:
    with open("data/fichas.json", "w", encoding="utf-8") as f:
        json.dump(fichas_salida, f, ensure_ascii=False, indent=2)
else:
    print(f"AVISO: base de fichas reales demasiado chica ({len(fichas_base)}). No se reescribe fichas.json.")


# Versión de datos: data.js la agrega como ?v= a products.json/fichas.json/
# novedades.json para que el celular (que cachea fetch() mucho más agresivo
# que los 600s del CDN de GitHub Pages) siempre pida el archivo nuevo después
# de cada corrida del cron, en vez de quedarse con la copia vieja.
import time as _time
with open("data/version.json", "w", encoding="utf-8") as f:
    json.dump({"v": int(_time.time())}, f)

print("Listo: data/products.json, data/fichas.json y data/novedades.json actualizados.")

# ---------- 8. SINCRONIZAR PRODUCTOS A NUESTRO SUPABASE ----------
# Upserta solo los registros que cambiaron respecto al estado anterior en Supabase.
# Si MY_SUPABASE_URL/MY_SUPABASE_SERVICE_KEY están configurados, sincroniza.
import subprocess as _sp

if MY_URL and MY_KEY:
    _PROD_URL = f"{MY_URL}/rest/v1/productos"
    _HEADERS_MY = [
        "-H", f"apikey: {MY_KEY}",
        "-H", f"Authorization: Bearer {MY_KEY}",
        "-H", "Content-Type: application/json",
        "-H", "Prefer: resolution=merge-duplicates",
    ]

    # Columnas que existen en nuestra tabla (sin p1 — no existe en el schema)
    _COLS = ["id", "b", "n", "s", "p", "c", "g", "st", "i", "nt"]

    def _norm_prod(r):
        row = {}
        for col in _COLS:
            v = r.get(col)
            if v == "": v = None
            row[col] = v
        return row

    # Bajar el estado actual de nuestra tabla para comparar
    _res = _sp.run(
        ["curl", "-s", _PROD_URL + "?select=id,st,p,g,nt,i",
         "-H", f"apikey: {MY_KEY}", "-H", f"Authorization: Bearer {MY_KEY}"],
        capture_output=True, text=True
    )
    try:
        _current = {r["id"]: r for r in json.loads(_res.stdout)}
    except Exception:
        _current = {}

    # Detectar cambios: stock, precio, género, notas, imagen
    _changed = []
    _new = []
    for r in registros:
        c = _current.get(r["id"])
        if c is None:
            _new.append(_norm_prod(r))
        elif (c.get("st") != r.get("st") or c.get("p") != r.get("p") or
              c.get("g") != r.get("g") or c.get("nt") != r.get("nt") or
              c.get("i") != r.get("i")):
            _changed.append(_norm_prod(r))

    _to_sync = _new + _changed
    if _to_sync:
        _BATCH = 100
        _synced = 0
        for _i in range(0, len(_to_sync), _BATCH):
            _batch = _to_sync[_i:_i+_BATCH]
            _body = json.dumps(_batch, ensure_ascii=False)
            _r = _sp.run(
                ["curl", "-s", "-X", "POST", _PROD_URL] + _HEADERS_MY + ["-d", _body],
                capture_output=True, text=True
            )
            if "error" in _r.stdout.lower():
                print(f"  Supabase sync error: {_r.stdout[:200]}")
                break
            _synced += len(_batch)
        print(f"Supabase sync: {len(_new)} nuevos, {len(_changed)} actualizados ({_synced} enviados)")
    else:
        print("Supabase sync: sin cambios")

