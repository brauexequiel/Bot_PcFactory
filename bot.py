
import os, time, logging, requests, datetime, random, sqlite3, locale, re
from urllib.parse import urlparse, parse_qs, urlencode, urlunparse
from dotenv import load_dotenv
from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.common.exceptions import TimeoutException, NoSuchElementException
from webdriver_manager.chrome import ChromeDriverManager

try:
    from fake_useragent import UserAgent
except Exception:
    UserAgent = None

# =========================
# LOCALE
# =========================
try:
    locale.setlocale(locale.LC_TIME, 'es_ES.UTF-8')
except locale.Error:
    try:
        locale.setlocale(locale.LC_TIME, 'es-ES')
    except locale.Error:
        pass

# =========================
# LOGGING
# =========================
logging.basicConfig(
    filename="log_pcfactory.txt",
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s"
)

# =========================
# ENV VARS
# =========================
load_dotenv()
TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN")
CHAT_ID = os.getenv("CHAT_ID")
CHECK_INTERVAL = int(os.getenv("CHECK_INTERVAL", 60))
MIN_DISCOUNT = float(os.getenv("MIN_DISCOUNT", 70))
ENVIAR_IMAGEN = os.getenv("ENVIAR_IMAGEN", "1") == "1"  # activar/desactivar fotos

# =========================
# DB
# =========================
DB_FILE = "pcfactory.db"

def inicializar_bd():
    with sqlite3.connect(DB_FILE) as cx:
        cur = cx.cursor()
        cur.execute("""
            CREATE TABLE IF NOT EXISTS productos (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                url TEXT NOT NULL UNIQUE,
                nombre TEXT NOT NULL,
                precio_transferencia INTEGER,
                precio_otros INTEGER,
                precio_normal INTEGER,
                precio_actual INTEGER NOT NULL,
                descuento REAL NOT NULL,
                fecha_primer_visto TEXT NOT NULL,
                fecha_ultimo_visto TEXT NOT NULL,
                fecha_envio_telegram TEXT,
                precio_ultimo_envio INTEGER
            )
        """ )
        cur.execute("""
            CREATE TABLE IF NOT EXISTS historico_precios (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                producto_id INTEGER NOT NULL,
                precio INTEGER NOT NULL,
                fecha_registro TEXT NOT NULL,
                FOREIGN KEY (producto_id) REFERENCES productos (id)
            )
        """ )
        cx.commit()

# =========================
# DRIVER
# =========================
def human_like_delay(min_delay=1.0, max_delay=2.2):
    time.sleep(random.uniform(min_delay, max_delay))

def setup_driver():
    options = webdriver.ChromeOptions()
    options.add_argument("--headless=new")
    options.add_argument("--disable-gpu")
    options.add_argument("--no-sandbox")
    options.add_argument("--disable-dev-shm-usage")
    options.add_argument("--disable-blink-features=AutomationControlled")
    options.add_argument("--window-size=1366,768")
    try:
        if UserAgent:
            ua = UserAgent().chrome
            options.add_argument(f"--user-agent={ua}")
    except Exception:
        pass
    return webdriver.Chrome(service=Service(ChromeDriverManager().install()), options=options)

# =========================
# AUX
# =========================
def format_clp(n: int) -> str:
    try:
        return ("$" + f"{int(n):,}").replace(",", ".")
    except Exception:
        return "$0"

def enviar_telegram_texto(msg):
    if not TELEGRAM_TOKEN or not CHAT_ID:
        logging.warning("Faltan TELEGRAM_TOKEN o CHAT_ID en .env; no se enviará Telegram.")
        return False
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    payload = {"chat_id": CHAT_ID, "text": msg, "parse_mode": "Markdown"}
    try:
        r = requests.post(url, json=payload, timeout=15)
        return r.status_code == 200
    except Exception as e:
        logging.warning(f"Telegram error (texto): {e}")
        return False

def enviar_telegram_foto(photo_url, caption):
    if not TELEGRAM_TOKEN or not CHAT_ID:
        logging.warning("Faltan TELEGRAM_TOKEN o CHAT_ID en .env; no se enviará Telegram.")
        return False
    api = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendPhoto"
    payload = {"chat_id": CHAT_ID, "photo": photo_url, "caption": caption, "parse_mode": "Markdown"}
    try:
        r = requests.post(api, data=payload, timeout=20)
        if r.status_code != 200:
            logging.warning(f"sendPhoto devolvió {r.status_code}: {r.text}")
        return r.status_code == 200
    except Exception as e:
        logging.warning(f"Telegram error (foto): {e}")
        return False

num_re = re.compile(r"[\d\.]+")

def normalizar_precio(texto):
    if not texto:
        return 0
    m = num_re.search(texto.replace("\xa0", " ").replace("\u00a0"," "))
    try:
        if m:
            return int(m.group(0).replace(".", ""))
        return int(texto.replace("$","").replace(".","").strip())
    except Exception:
        return 0

def url_set_query(url, **params):
    u = urlparse(url)
    q = parse_qs(u.query)
    for k, v in params.items():
        if v is None:
            q.pop(k, None)
        else:
            q[k] = [str(v)]
    new_q = urlencode({k:v[0] for k,v in q.items()})
    return urlunparse((u.scheme or "https", u.netloc or "www.pcfactory.cl", u.path, u.params, new_q, u.fragment))

# =========================
# DB HANDLER
# =========================
def gestionar_producto(datos):
    ahora = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    mes = datetime.datetime.now().strftime("%Y-%m")
    with sqlite3.connect(DB_FILE) as cx:
        cur = cx.cursor()
        cur.execute("""
            INSERT INTO productos (url, nombre, precio_transferencia, precio_otros, precio_normal, precio_actual, descuento, fecha_primer_visto, fecha_ultimo_visto)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(url) DO UPDATE SET
                precio_transferencia=excluded.precio_transferencia,
                precio_otros=excluded.precio_otros,
                precio_normal=excluded.precio_normal,
                precio_actual=excluded.precio_actual,
                descuento=excluded.descuento,
                fecha_ultimo_visto=excluded.fecha_ultimo_visto
        """, (
            datos["url"], datos["nombre"], datos["precio_transferencia"], datos["precio_otros"],
            datos["precio_normal"], datos["precio_actual"], datos["descuento"], ahora, ahora
        ))
        cur.execute("SELECT id FROM productos WHERE url=?", (datos["url"],))
        pid = cur.fetchone()[0]
        cur.execute("SELECT fecha_registro FROM historico_precios WHERE producto_id=? ORDER BY fecha_registro DESC LIMIT 1", (pid,))
        last = cur.fetchone()
        if not last or datetime.datetime.strptime(last[0], "%Y-%m-%d %H:%M:%S").strftime("%Y-%m") != mes:
            cur.execute("INSERT INTO historico_precios (producto_id, precio, fecha_registro) VALUES (?, ?, ?)", (pid, datos["precio_actual"], ahora))
        cx.commit()
        return pid

# =========================
# SCRAPER
# =========================
def obtener_cards(driver):
    # Preferimos anchors con href de producto. Si no hay, devolvemos vacío y usaremos fallback.
    cards = driver.find_elements(By.CSS_SELECTOR, "a.products__item[href*='/producto/']")
    if cards:
        return cards
    # Otra variación posible
    cards = driver.find_elements(By.CSS_SELECTOR, "a[href*='/producto/'].products__item")
    return cards

def extraer_info_de_card(card):
    # URL del producto (si el card es <a>):
    href = card.get_attribute("href")
    if href and href.startswith("//"):
        href = "https:" + href
    url = href if (href and "/producto/" in href) else None

    # Nombre (h2/h3) o alt/data-gtag-title del <img>
    nombre = ""
    for sel in ["h2.products__item__info__name", "h3.products__item__info__name"]:
        try:
            nombre = card.find_element(By.CSS_SELECTOR, sel).text.strip()
            if nombre: break
        except Exception:
            continue
    if not nombre:
        try:
            img = card.find_element(By.CSS_SELECTOR, "img")
            nombre = (img.get_attribute("data-gtag-title") or img.get_attribute("alt") or "").strip()
        except Exception:
            pass

    # Foto
    foto = ""
    try:
        img = card.find_element(By.CSS_SELECTOR, "img[data-gtag-creativename]")
        foto = img.get_attribute("src") or ""
    except Exception:
        try:
            img = card.find_element(By.CSS_SELECTOR, "img")
            foto = img.get_attribute("src") or ""
        except Exception:
            pass

    # Precios
    precio_transferencia = 0
    precio_otros = 0
    precio_normal = 0
    try:
        p_transf = card.find_element(By.CSS_SELECTOR, "p.products__item__info__price")
        precio_transferencia = normalizar_precio(p_transf.text)
    except Exception:
        pass
    try:
        p_otros = card.find_element(By.CSS_SELECTOR, "p.products__item__info__price_others")
        precio_otros = normalizar_precio(p_otros.text)
    except Exception:
        pass
    # puede venir como span o p
    for sel in ["span.products__item__info__reference_price", "p.products__item__info__reference_price"]:
        if precio_normal == 0:
            try:
                p_norm = card.find_element(By.CSS_SELECTOR, sel)
                precio_normal = normalizar_precio(p_norm.text)
            except Exception:
                pass

    # Stock (solo Telegram)
    try:
        stock = card.find_element(By.CSS_SELECTOR, "span.products__item__info__unidades").text.strip()
    except Exception:
        stock = "N/D"

    # Si no logramos URL aún, construir desde data-gtag-creativename
    if not url:
        try:
            img = card.find_element(By.CSS_SELECTOR, "img[data-gtag-creativename]")
            slug = img.get_attribute("data-gtag-creativename")
            if slug:
                url = f"https://www.pcfactory.cl/producto/{slug}?origin=PCF"
        except Exception:
            pass

    return {
        "url": url, "nombre": nombre, "foto": foto,
        "precio_transferencia": precio_transferencia,
        "precio_otros": precio_otros,
        "precio_normal": precio_normal,
        "stock": stock
    }

def scrapear_categoria(driver, url_cat):
    # Forzar size=12
    if "size=" not in url_cat:
        url_cat = url_set_query(url_cat, size=12)
    logging.info(f"Scraping categoría: {url_cat}")
    driver.get(url_cat)
    human_like_delay()
    pagina = 0
    vistos = set()

    while True:
        try:
            pagina += 1
            logging.info(f"Procesando página {pagina} de {url_cat}")
            # Espera a que aparezcan cards o, en su defecto, nombres (h2/h3) o imágenes con data-gtag-creativename
            WebDriverWait(driver, 30).until(
                lambda d: (
                    d.find_elements(By.CSS_SELECTOR, "a.products__item[href*='/producto/']") or
                    d.find_elements(By.CSS_SELECTOR, "h2.products__item__info__name, h3.products__item__info__name") or
                    d.find_elements(By.CSS_SELECTOR, "img[data-gtag-creativename]")
                )
            )

            cards = obtener_cards(driver)
            if not cards:
                # Fallback: subir desde h2/h3 hasta el ancestro con clase products__item (puede ser <a>)
                name_nodes = driver.find_elements(By.CSS_SELECTOR, "h2.products__item__info__name, h3.products__item__info__name")
                for node in name_nodes:
                    try:
                        card = node.find_element(By.XPATH, "./ancestor::*[contains(@class,'products__item')][1]")
                        cards.append(card)
                    except Exception:
                        continue

            logging.info(f"Cards detectados: {len(cards)}")
            if not cards:
                logging.info("No se encontraron productos en la página actual.")
                break

            for card in cards:
                try:
                    info = extraer_info_de_card(card)
                    url = info["url"]
                    nombre = info["nombre"]
                    if not url or not nombre:
                        continue
                    if url in vistos:
                        continue
                    vistos.add(url)

                    precio_transferencia = info["precio_transferencia"]
                    precio_otros = info["precio_otros"]
                    precio_normal = info["precio_normal"]
                    stock = info["stock"]
                    foto = info["foto"]

                    # Precio actual (prioridad transferencia > otros > normal)
                    precio_actual = 0
                    for v in (precio_transferencia, precio_otros, precio_normal):
                        if v and v > 0:
                            precio_actual = v
                            break

                    base = precio_normal if precio_normal and precio_normal > 0 else precio_otros
                    descuento = round((1 - precio_actual / base) * 100, 1) if base and base > 0 and precio_actual > 0 else 0

                    datos = {
                        "url": url, "nombre": nombre,
                        "precio_transferencia": precio_transferencia,
                        "precio_otros": precio_otros,
                        "precio_normal": precio_normal,
                        "precio_actual": precio_actual,
                        "descuento": descuento
                    }
                    pid = gestionar_producto(datos)

                    # Enviar alerta si supera MIN_DISCOUNT
                    if pid and descuento >= MIN_DISCOUNT:
                        with sqlite3.connect(DB_FILE) as cx:
                            cur = cx.cursor()
                            cur.execute("SELECT precio_ultimo_envio FROM productos WHERE id=?", (pid,))
                            prev = cur.fetchone()
                            if not prev or prev[0] != precio_actual:
                                caption = (
                                    f"*{nombre}*\n"
                                    f"[Ver producto]({url})\n"
                                    f"💳 Transferencia: *{format_clp(precio_transferencia)}*\n"
                                    f"💵 Otros medios: {format_clp(precio_otros)}\n"
                                    f"🏷 Normal: {format_clp(precio_normal)}\n"
                                    f"📉 Descuento: *{descuento}%*\n"
                                    f"📦 Stock: {stock}"
                                )
                                enviado = False
                                if ENVIAR_IMAGEN and foto:
                                    enviado = enviar_telegram_foto(foto, caption)
                                if not enviado:
                                    enviado = enviar_telegram_texto(caption)
                                if enviado:
                                    ahora = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                                    cur.execute("UPDATE productos SET fecha_envio_telegram=?, precio_ultimo_envio=? WHERE id=?", (ahora, precio_actual, pid))
                                    cx.commit()
                except Exception as e:
                    logging.warning(f"Error producto: {e}")

            # Paginación
            try:
                anchors = driver.find_elements(By.CSS_SELECTOR, "a[title^='Página']")
                max_page = 1
                for a in anchors:
                    try:
                        t = (a.get_attribute("title") or "").strip()
                        if t.lower().startswith("página"):
                            n = int(re.sub(r"\D", "", t))
                            max_page = max(max_page, n)
                    except:
                        continue

                u = urlparse(driver.current_url)
                qs = parse_qs(u.query)
                cur_page = int(qs.get("page", ["1"])[0])

                if cur_page < max_page:
                    next_url = url_set_query(driver.current_url, page=cur_page + 1)
                    logging.info(f"Avanzando a página {cur_page+1} de {max_page}: {next_url}")
                    driver.get(next_url)
                    vistos.clear()
                    human_like_delay()
                    continue
                else:
                    logging.info("No hay más páginas en esta categoría.")
                    break
            except Exception as e:
                logging.info(f"Fin de categoría o paginación no encontrada: {e}")
                break

        except TimeoutException:
            logging.info("Timeout esperando productos.")
            break

# =========================
# CATEGORÍAS
# =========================
def obtener_categorias():
    return [
        "https://www.pcfactory.cl/categoria/computadores-y-tablets?size=12",
        "https://www.pcfactory.cl/categoria/partes-y-piezas-componentes?size=12",
        "https://www.pcfactory.cl/categoria/smartphones-y-wearables?size=12",
        "https://www.pcfactory.cl/categoria/gamer-y-poder-grafico?size=12",
        "https://www.pcfactory.cl/categoria/ups-energia-y-energia-solar?size=12",
        "https://www.pcfactory.cl/categoria/accesorios-y-perifericos?size=12",
        "https://www.pcfactory.cl/categoria/monitores-y-proyectores?size=12",
        "https://www.pcfactory.cl/categoria/almacenamiento-y-discos-duros?size=12",
        "https://www.pcfactory.cl/categoria/impresoras-y-suministros?size=12",
        "https://www.pcfactory.cl/categoria/smart-tv-y-audio?size=12",
        "https://www.pcfactory.cl/categoria/conectividad-y-redes?size=12",
        "https://www.pcfactory.cl/categoria/video-fotografia-y-drones?size=12",
        "https://www.pcfactory.cl/categoria/hogar-y-seguridad?size=12",
        "https://www.pcfactory.cl/categoria/automovil-gps-y-outdoor?size=12",
        "https://www.pcfactory.cl/categoria/electronica-y-robotica?size=12"
    ]

# =========================
# MAIN
# =========================
if __name__ == "__main__":
    inicializar_bd()
    logging.info(f"🚀 Bot PCFactory iniciado. Intervalo {CHECK_INTERVAL}s, min desc {MIN_DISCOUNT}%")
    driver = setup_driver()
    while True:
        try:
            inicio = datetime.datetime.now()
            for c in obtener_categorias():
                scrapear_categoria(driver, c)
            fin = datetime.datetime.now()
            logging.info(f"✅ Ciclo completado en {fin - inicio}")
            time.sleep(CHECK_INTERVAL)
        except Exception as e:
            logging.error(f"Error crítico: {e}", exc_info=True)
            try: driver.quit()
            except: pass
            driver = setup_driver()
            time.sleep(60)
