"""
DespachoWeb — importación de pedidos desde la tienda WooCommerce (huentelauquen.cl).

Lee pedidos pagados por la API REST oficial de WooCommerce (clave de SOLO LECTURA)
y los guarda en `Orden` / `Detalle O.C` con el mismo formato que la carga por PDF:
- totales por línea con IVA incluido (lo que pagó el cliente);
- una línea «Envío» cuando el despacho tiene costo;
- estado inicial «Retiro Costanera» si el método de envío es retiro, si no «Pendiente».

Bajo demanda (botón en /despacho-web), sin cron: una llamada por página de 100 pedidos.
No guarda PDF: el comprobante se imprime desde los datos (ruta /ordenes/<n>/imprimir).
"""
from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any, Optional

import requests

from utils.despacho_web_service import (
    OrdenDuplicadaError,
    guardar_orden,
    orden_existe,
)
from utils.env_config import woo_settings

# Estados WooCommerce que significan «pagado» (los demás no van a despacho).
ESTADOS_PAGADOS = ("completed", "processing")

TIMEOUT_S = 25
MAX_PAGINAS = 10  # 1.000 pedidos como máximo por importación

# Comunas que la tienda usa como «Región» (código CL_xxx → nombre).
# Respaldo si /data/countries/cl no responde; se completa con la API al importar.
COMUNAS_RESPALDO = {
    "CL_134": "Cerrillos", "CL_135": "Cerro Navia", "CL_157": "Colina",
    "CL_162": "Conchalí", "CL_163": "Concón", "CL_182": "El Bosque",
    "CL_189": "Estación Central", "CL_209": "Huechuraba", "CL_211": "Independencia",
    "CL_217": "La Cisterna", "CL_220": "La Florida", "CL_221": "La Granja",
    "CL_225": "La Reina", "CL_235": "Las Condes", "CL_244": "Lo Barnechea",
    "CL_245": "Lo Espejo", "CL_246": "Lo Prado", "CL_261": "Macul",
    "CL_263": "Maipú", "CL_287": "Ñuñoa", "CL_306": "Pedro Aguirre Cerda",
    "CL_313": "Peñalolén", "CL_329": "Providencia", "CL_332": "Pudahuel",
    "CL_350": "Quilicura", "CL_357": "Quinta Normal", "CL_363": "Recoleta",
    "CL_365": "Renca", "CL_391": "San Joaquín", "CL_394": "San Miguel",
    "CL_401": "San Ramón", "CL_408": "Santiago", "CL_432": "Valparaíso",
    "CL_440": "Viña del Mar", "CL_441": "Vitacura",
}

_cache_comunas: dict[str, str] = {}


class WooNoConfigurado(Exception):
    pass


class WooError(Exception):
    pass


def _get(path: str, params: Optional[dict] = None) -> requests.Response:
    cfg = woo_settings()
    if not cfg["configurado"]:
        raise WooNoConfigurado(
            "Falta configurar WOO_CONSUMER_KEY y WOO_CONSUMER_SECRET en el servidor."
        )
    url = f"{cfg['url']}/wp-json/wc/v3/{path.lstrip('/')}"
    try:
        r = requests.get(
            url,
            params=params or {},
            auth=(cfg["key"], cfg["secret"]),
            timeout=TIMEOUT_S,
            headers={"User-Agent": "HuenteDespachoWeb/1.0"},
        )
    except requests.RequestException as e:
        raise WooError(f"No se pudo conectar con la tienda: {e.__class__.__name__}") from e
    if r.status_code in (401, 403):
        raise WooError("La tienda rechazó la clave de API (revise que sea de Lectura y esté vigente).")
    if r.status_code >= 400:
        raise WooError(f"La tienda respondió {r.status_code}.")
    return r


def mapa_comunas() -> dict[str, str]:
    if _cache_comunas:
        return _cache_comunas
    mapa = dict(COMUNAS_RESPALDO)
    try:
        estados = _get("data/countries/cl").json().get("states") or []
        for s in estados:
            if s.get("code") and s.get("name"):
                mapa[s["code"]] = s["name"]
    except (WooError, ValueError):
        pass
    _cache_comunas.update(mapa)
    return _cache_comunas


def listar_pedidos_pagados(desde: date) -> list[dict]:
    pedidos: list[dict] = []
    for pagina in range(1, MAX_PAGINAS + 1):
        r = _get(
            "orders",
            {
                "after": f"{desde.isoformat()}T00:00:00",
                "status": ",".join(ESTADOS_PAGADOS),
                "per_page": 100,
                "page": pagina,
                "orderby": "id",
                "order": "asc",
            },
        )
        lote = r.json() or []
        pedidos.extend(lote)
        if len(lote) < 100:
            break
    return pedidos


def _num(v) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def _txt(v) -> str:
    return re.sub(r"\s+", " ", str(v or "")).strip()


def _es_retiro(pedido: dict) -> bool:
    for s in pedido.get("shipping_lines") or []:
        if s.get("method_id") == "local_pickup" or re.search(
            r"retiro", s.get("method_title") or "", re.I
        ):
            return True
    return False


def pedido_a_orden(pedido: dict, comunas: dict[str, str]) -> tuple[dict, list[dict]]:
    """Convierte un pedido WooCommerce al formato de `guardar_orden`."""
    env = pedido.get("shipping") or {}
    fac = pedido.get("billing") or {}

    def campo(k: str) -> str:
        return _txt(env.get(k)) or _txt(fac.get(k))

    nombre_env = _txt(f"{env.get('first_name') or ''} {env.get('last_name') or ''}")
    nombre_fac = _txt(f"{fac.get('first_name') or ''} {fac.get('last_name') or ''}")
    cliente = nombre_env or nombre_fac

    codigo = campo("state")
    comuna = comunas.get(codigo) or _txt(env.get("city")) or _txt(fac.get("city")) or codigo

    calle = campo("address_1")
    extra = campo("address_2")
    obs_partes = []
    if extra and extra.lower() not in calle.lower():
        obs_partes.append(extra)
    if nombre_fac and nombre_env and nombre_fac.lower() != nombre_env.lower():
        obs_partes.append(f"Compra: {nombre_fac}")
    nota = _txt(pedido.get("customer_note"))
    if nota:
        obs_partes.append(f"Nota cliente: {nota}")

    fecha = (pedido.get("date_created") or "")[:10] or date.today().isoformat()

    orden = {
        "n_orden": str(pedido.get("number") or pedido.get("id")),
        "fecha_oc": fecha,
        "cliente": cliente,
        "estado": "Retiro Costanera" if _es_retiro(pedido) else "Pendiente",
        "transporte": "",
        "calle": calle,
        "comuna": comuna,
        "celular": _txt(fac.get("phone")) or _txt(env.get("phone")),
        "email": _txt(fac.get("email")),
        "url": "",
        "obs": " · ".join(obs_partes)[:250],
    }

    lineas: list[dict] = []
    for it in pedido.get("line_items") or []:
        total = round(_num(it.get("total")) + _num(it.get("total_tax")))
        lineas.append(
            {
                "producto": _txt(it.get("name")),
                "cantidad": _num(it.get("quantity")) or 1,
                "total": total,
                "sku": _txt(it.get("sku")) or None,
            }
        )
    envio = round(
        sum(_num(s.get("total")) + _num(s.get("total_tax")) for s in pedido.get("shipping_lines") or [])
    )
    if envio > 0:
        lineas.append({"producto": "Envío", "cantidad": 1, "total": envio, "sku": None})
    return orden, lineas


def importar_pedidos(conn, desde: date, usuario: str) -> dict[str, Any]:
    """
    Trae pedidos pagados desde `desde` y guarda los que no existen.
    Devuelve {importadas: [...], existentes: n, errores: [(n_orden, msg)], revisados: n}.
    """
    pedidos = listar_pedidos_pagados(desde)
    comunas = mapa_comunas() if pedidos else {}
    importadas: list[dict] = []
    errores: list[tuple[str, str]] = []
    existentes = 0

    for p in pedidos:
        n = str(p.get("number") or p.get("id"))
        with conn.cursor() as cur:
            if orden_existe(cur, n):
                existentes += 1
                continue
        try:
            orden, lineas = pedido_a_orden(p, comunas)
            guardar_orden(conn, orden, lineas, f"{usuario} (tienda web)", None)
            importadas.append(
                {"n_orden": n, "cliente": orden["cliente"], "comuna": orden["comuna"], "estado": orden["estado"]}
            )
        except OrdenDuplicadaError:
            existentes += 1
        except ValueError as e:
            errores.append((n, str(e)))
        except Exception as e:  # noqa: BLE001 — se informa y sigue con el resto
            errores.append((n, f"Error inesperado: {e.__class__.__name__}"))

    return {
        "revisados": len(pedidos),
        "importadas": importadas,
        "existentes": existentes,
        "errores": errores,
        "hora": datetime.now().strftime("%H:%M"),
    }


# ── Factura PDF original de la tienda (plugin PDF Invoices & Packing Slips) ──
# Requiere en la tienda: PDF Invoices → Avanzados → «Tipo de acceso al enlace del
# documento» = Completo (el enlace se abre con la clave secreta del pedido).
# El PDF se pide en el momento y se entrega al navegador; no se guarda en disco.

MAX_FACTURAS_LOTE = 25


def _n_valido(n_orden: str) -> str:
    n = str(n_orden or "").strip()
    if not re.fullmatch(r"\d{1,10}", n):
        raise WooError(f"N° de pedido no válido: {n_orden!r}")
    return n


def _claves_pedidos(numeros: list[str]) -> dict[str, tuple[int, str]]:
    """n_orden → (id, order_key) en una sola llamada a la API."""
    ns = [_n_valido(n) for n in numeros]
    datos = _get(
        "orders",
        {"include": ",".join(ns), "per_page": 100, "_fields": "id,number,order_key"},
    ).json() or []
    out = {}
    for d in datos:
        if d.get("order_key"):
            out[str(d.get("number") or d.get("id"))] = (d.get("id"), d["order_key"])
    return out


def _pdf_factura(pedido_id, clave: str, n: str) -> bytes:
    cfg = woo_settings()
    try:
        r = requests.get(
            f"{cfg['url']}/wp-admin/admin-ajax.php",
            params={
                "action": "generate_wpo_wcpdf",
                "document_type": "invoice",
                "order_ids": pedido_id,
                "access_key": clave,
            },
            timeout=40,
            headers={"User-Agent": "HuenteDespachoWeb/1.0"},
        )
    except requests.RequestException as e:
        raise WooError(f"No se pudo obtener la factura {n}: {e.__class__.__name__}") from e
    if r.status_code != 200 or not r.content.startswith(b"%PDF"):
        raise WooError(
            f"La tienda no entregó la factura {n} (revise el acceso «Completo» en PDF Invoices)."
        )
    return r.content


def descargar_factura_pdf(n_orden: str) -> bytes:
    n = _n_valido(n_orden)
    claves = _claves_pedidos([n])
    if n not in claves:
        raise WooError(f"El pedido {n} no existe en la tienda.")
    return _pdf_factura(claves[n][0], claves[n][1], n)


def facturas_pdf_combinadas(numeros: list[str]) -> tuple[bytes, list[str]]:
    """
    Une en un solo PDF las facturas de varios pedidos (en memoria). Devuelve (pdf, fallidos).
    La tienda tarda varios segundos por factura: se piden de a 4 en paralelo.
    """
    from concurrent.futures import ThreadPoolExecutor
    from io import BytesIO

    from pypdf import PdfReader, PdfWriter

    numeros = [n for n in numeros if re.fullmatch(r"\d{1,10}", str(n))][:MAX_FACTURAS_LOTE]
    claves = _claves_pedidos(numeros) if numeros else {}

    def bajar(n):
        if n not in claves:
            return n, None
        try:
            return n, _pdf_factura(claves[n][0], claves[n][1], n)
        except Exception:  # noqa: BLE001
            return n, None

    with ThreadPoolExecutor(max_workers=4) as ex:
        resultados = dict(ex.map(bajar, numeros))

    writer = PdfWriter()
    fallidos: list[str] = []
    for n in numeros:  # respeta el orden pedido
        pdf = resultados.get(n)
        if not pdf:
            fallidos.append(n)
            continue
        try:
            for page in PdfReader(BytesIO(pdf)).pages:
                writer.add_page(page)
        except Exception:  # noqa: BLE001
            fallidos.append(n)
    if not writer.pages:
        return b"", fallidos
    out = BytesIO()
    writer.write(out)
    return out.getvalue(), fallidos
