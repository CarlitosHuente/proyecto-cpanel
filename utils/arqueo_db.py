"""
Conexión MySQL compartida dentro de una misma petición del módulo Arqueo de caja.

Antes cada helper abría su propia conexión (4–8 por página). Ahora la primera llamada
abre una y las siguientes la reutilizan; se cierra sola al terminar la petición.
`close()` del objeto devuelto no hace nada, así el código existente con
`try/finally: conn.close()` sigue funcionando igual.

Fuera de una petición Flask (scripts, cron) devuelve una conexión normal.
"""
from flask import g, has_request_context

from utils.db import get_db_connection

_G_KEY = "_arqueo_conn"


class _ConexionPeticion:
    __slots__ = ("_c",)

    def __init__(self, conn):
        self._c = conn

    def __getattr__(self, name):
        return getattr(self._c, name)

    def close(self):  # se cierra en cerrar_conexion_peticion()
        pass


def conexion_arqueo():
    if not has_request_context():
        return get_db_connection()
    c = g.get(_G_KEY)
    if c is None:
        c = _ConexionPeticion(get_db_connection())
        setattr(g, _G_KEY, c)
    return c


def cerrar_conexion_peticion(_exc=None):
    c = g.pop(_G_KEY, None)
    if c is None:
        return
    raw = c._c
    try:
        # Todas las escrituras del módulo hacen commit explícito; esto solo
        # cierra la transacción de lectura abierta.
        raw.rollback()
    except Exception:
        pass
    try:
        raw.close()
    except Exception:
        pass
