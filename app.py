
# Al principio de app.py
from dotenv import load_dotenv
load_dotenv() # Carga las variables del archivo .env

from flask import Flask, redirect, request, flash
from routes.auth_routes import auth_bp
from routes.dashboard_routes import dashboard_bp
from routes.ventas_routes import ventas_bp
from routes.seremi_routes import seremi_bp
from routes.config_routes import config_bp
from datetime import timedelta
from routes.contab_routes import contab_bp
from utils.sheet_cache import obtener_fecha_actualizacion
from utils.auth import tiene_permiso, tiene_seccion, login_requerido
from utils.secret_key import obtener_secret_key
from utils.safe_redirect import url_interna_segura
from routes.finanzas_routes import finanzas_bp
from routes.sucursales_routes import sucursales_bp
from routes.fabrica_routes import fabrica_bp
from routes.costeo_routes import costeo_bp
from routes.utilidades_routes import utilidades_bp
from routes.precios_routes import precios_bp
from routes.arqueo_caja_routes import arqueo_caja_bp
from routes.despacho_web_routes import despacho_web_bp
from routes.despacho_entregas_routes import entregas_bp
from routes.locales_routes import locales_bp
from routes.buk_routes import buk_bp
from routes.fabrica_papaya_routes import fabrica_papaya_bp
from routes.drive_prueba_routes import drive_prueba_bp
from routes.fxr_routes import fxr_bp
from routes.reporteria_routes import reporteria_bp
from routes.fideliza_routes import fideliza_bp
from routes.consultas_routes import consultas_bp
import os

BASE_DIR = os.path.abspath(os.path.dirname(__file__))

from utils.formato_dinero import dinero_presentacion, metrico_presentacion
from utils.formato_fecha import fecha_ddmmaaaa

app = Flask(__name__, template_folder=os.path.join(BASE_DIR, 'templates'))
app.permanent_session_lifetime = timedelta(minutes=45) #Tiempo Maximo de inactividad.
app.secret_key = obtener_secret_key()
# Repartidores (rol despacho) mantienen la sesión 12 h en el celular; el resto, 45 min de inactividad.
from utils.sesion_roles import SesionPorRol
app.session_interface = SesionPorRol()

# Cookies de sesión: HttpOnly + SameSite=Lax siempre.
# Secure: apagado por defecto (local HTTP y deploy sin tocar cPanel).
# En HostChile con HTTPS conviene SESSION_COOKIE_SECURE=1 (opcional).
_secure_env = (os.environ.get("SESSION_COOKIE_SECURE") or "").strip().lower()
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = _secure_env in ("1", "true", "yes", "on")

# Tamaño máximo por petición (subidas). Evita que un archivo gigante tumbe el proceso.
# Default 150 MB (cargas de ventas: hasta 5 Excel). Ajustable con MAX_UPLOAD_MB.
try:
    _max_upload_mb = float(os.environ.get("MAX_UPLOAD_MB") or 150)
except ValueError:
    _max_upload_mb = 150
app.config["MAX_CONTENT_LENGTH"] = int(_max_upload_mb * 1024 * 1024)

UPLOAD_FOLDER_CONTAB = os.path.join(BASE_DIR, "uploads", "contab")
# Crea la carpeta si no existe
os.makedirs(UPLOAD_FOLDER_CONTAB, exist_ok=True)

# Deja la ruta disponible para toda la app
app.config["UPLOAD_FOLDER_CONTAB"] = UPLOAD_FOLDER_CONTAB
# Guardar imagenes
UPLOAD_FOLDER_ANUNCIOS = os.path.join(BASE_DIR, "uploads", "anuncios")
os.makedirs(UPLOAD_FOLDER_ANUNCIOS, exist_ok=True)
app.config["UPLOAD_FOLDER_ANUNCIOS"] = UPLOAD_FOLDER_ANUNCIOS


@app.context_processor
def inyectar_fecha_actualizacion():
    return {
        "fecha_actualizacion": obtener_fecha_actualizacion("comercial")  # puedes cambiar por el que consideres principal
    }

app.register_blueprint(ventas_bp)
app.register_blueprint(auth_bp)
app.register_blueprint(dashboard_bp)
app.register_blueprint(seremi_bp)
app.register_blueprint(contab_bp)
app.register_blueprint(config_bp)
app.register_blueprint(finanzas_bp)
app.register_blueprint(sucursales_bp)
app.register_blueprint(fabrica_bp)
app.register_blueprint(costeo_bp)
app.register_blueprint(utilidades_bp)
app.register_blueprint(precios_bp)
app.register_blueprint(arqueo_caja_bp)
app.register_blueprint(despacho_web_bp)
app.register_blueprint(entregas_bp)
app.register_blueprint(locales_bp)
app.register_blueprint(buk_bp)
app.register_blueprint(fabrica_papaya_bp)
app.register_blueprint(drive_prueba_bp)
app.register_blueprint(fxr_bp)
app.register_blueprint(reporteria_bp)
app.register_blueprint(fideliza_bp)
app.register_blueprint(consultas_bp)



## CArga de archivos
UPLOAD_FOLDER = os.path.join(os.getcwd(), 'uploads', 'contab')
os.makedirs(UPLOAD_FOLDER, exist_ok=True)

app.config['UPLOAD_FOLDER_CONTAB'] = UPLOAD_FOLDER


@app.before_request
def _sincronizar_permisos_desde_disco():
    """Evita menú desactualizado entre workers o tras guardar en Centro de Accesos."""
    from utils.auth import recargar_permisos
    from utils.roles_config import sincronizar_si_cambio

    if sincronizar_si_cambio():
        recargar_permisos()


@app.after_request
def _cabeceras_seguridad(resp):
    """Cabeceras HTTP básicas de seguridad (no cambian el funcionamiento de las pantallas)."""
    h = resp.headers
    h.setdefault("X-Content-Type-Options", "nosniff")
    h.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    # Impide que otro sitio muestre la app dentro de un iframe (clickjacking).
    # SECURITY_FRAME_OPTIONS=off lo desactiva si alguna pantalla se embebe desde otro dominio.
    frame = (os.environ.get("SECURITY_FRAME_OPTIONS") or "SAMEORIGIN").strip()
    if frame.lower() not in ("", "off", "0", "false", "no"):
        h.setdefault("X-Frame-Options", frame)
    if app.config.get("SESSION_COOKIE_SECURE"):
        h.setdefault("Strict-Transport-Security", "max-age=31536000")
    return resp


@app.errorhandler(413)
def _archivo_demasiado_grande(_e):
    limite = int(app.config["MAX_CONTENT_LENGTH"] / (1024 * 1024))
    msg = f"El archivo supera el máximo permitido ({limite} MB)."
    quiere_json = request.is_json or request.accept_mimetypes.best == "application/json" or (
        request.headers.get("X-Requested-With") == "XMLHttpRequest"
    )
    if quiere_json or request.path.startswith("/api/"):
        return {"success": False, "ok": False, "error": msg}, 413
    flash(msg, "danger")
    return redirect(url_interna_segura(request.referrer, fallback="/")), 303


@app.context_processor
def utility_processor():
    """Esto permite usar la función tiene_permiso dentro de los HTML"""
    return dict(tiene_permiso=tiene_permiso, tiene_seccion=tiene_seccion)


@app.template_filter("dinero")
def filtro_dinero(val):
    """Montos en pantalla sin decimales (pesos). Ver `utils/formato_dinero.py` y bitácora."""
    return dinero_presentacion(val)


@app.template_filter("metrico")
def filtro_metrico(val, decimales=2):
    """Kg, litros, etc.: máximo decimales (default 2). Ver bitácora sección K."""
    try:
        d = int(decimales)
    except (TypeError, ValueError):
        d = 2
    return metrico_presentacion(val, decimales=max(0, min(d, 6)))


@app.template_filter("ddmmaaaa")
def filtro_ddmmaaaa(val, con_hora=False):
    """Fecha DDMMAAAA (ej. 28052026). Ver `utils/formato_fecha.py`."""
    out = fecha_ddmmaaaa(val, con_hora=bool(con_hora))
    return out if out else "—"

@app.route("/refresh")
@login_requerido
def refresh_global():
    from utils.sheet_cache import refrescar_todo_el_cache
    refrescar_todo_el_cache()
    flash("✅ Datos actualizados con éxito", "success")
    destino = url_interna_segura(request.referrer, fallback="/")
    return redirect(destino)





#WEB
if __name__ == "__main__":
    port = int(os.environ.get("PORT", 10000))
    app.run(host="0.0.0.0", port=port)


#LOCAL
#if __name__ == "__main__":
 #   app.run(debug=True, port=5000)
