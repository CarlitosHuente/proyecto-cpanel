"""
Consultas IA — historial y control de gasto (tabla `consultas_ia`, se crea sola).

Variables de entorno:
  CONSULTAS_TOPE_USD_MES       tope de gasto mensual de toda la app (default 30; el plan Team
                               con 2 asientos Standard trae USD 40/mes de créditos de API)
  CONSULTAS_MAX_DIA_USUARIO    máximo de consultas por usuario al día (default 40)
"""

from __future__ import annotations

import json
import os
from typing import List, Optional

from utils.db import get_db_connection

DDL = """
CREATE TABLE IF NOT EXISTS consultas_ia (
    id INT AUTO_INCREMENT PRIMARY KEY,
    usuario VARCHAR(190) NOT NULL,
    pregunta TEXT NOT NULL,
    respuesta_md MEDIUMTEXT NULL,
    pasos_json MEDIUMTEXT NULL,
    modelo VARCHAR(60) NULL,
    simulacion TINYINT NOT NULL DEFAULT 0,
    tokens_entrada INT NOT NULL DEFAULT 0,
    tokens_salida INT NOT NULL DEFAULT 0,
    tokens_cache INT NOT NULL DEFAULT 0,
    costo_usd DECIMAL(10,6) NOT NULL DEFAULT 0,
    segundos DECIMAL(6,1) NULL,
    error VARCHAR(500) NULL,
    creado_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    KEY idx_cia_usuario (usuario, creado_at),
    KEY idx_cia_fecha (creado_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""

DDL_PROYECTOS = [
    """
    CREATE TABLE IF NOT EXISTS consultas_proyecto (
        id INT AUTO_INCREMENT PRIMARY KEY,
        usuario VARCHAR(190) NOT NULL,
        nombre VARCHAR(160) NOT NULL,
        empresa VARCHAR(20) NOT NULL DEFAULT 'comercial',
        contexto MEDIUMTEXT NULL,
        resumen MEDIUMTEXT NULL,
        resumen_hasta_id INT NOT NULL DEFAULT 0,
        archivado TINYINT NOT NULL DEFAULT 0,
        creado_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
        actualizado_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
        KEY idx_cp_usuario (usuario, archivado)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
    """
    CREATE TABLE IF NOT EXISTS consultas_proyecto_msg (
        id INT AUTO_INCREMENT PRIMARY KEY,
        proyecto_id INT NOT NULL,
        usuario VARCHAR(190) NOT NULL,
        rol VARCHAR(10) NOT NULL,
        contenido MEDIUMTEXT NOT NULL,
        pasos_json MEDIUMTEXT NULL,
        modelo VARCHAR(60) NULL,
        tokens_entrada INT NOT NULL DEFAULT 0,
        tokens_salida INT NOT NULL DEFAULT 0,
        tokens_cache INT NOT NULL DEFAULT 0,
        costo_usd DECIMAL(10,6) NOT NULL DEFAULT 0,
        segundos DECIMAL(6,1) NULL,
        error VARCHAR(500) NULL,
        creado_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
        KEY idx_cpm_proy (proyecto_id, id),
        KEY idx_cpm_fecha (creado_at)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
]

_tabla_ok = False


def _float_env(nombre: str, defecto: float) -> float:
    try:
        return float(os.environ.get(nombre) or defecto)
    except ValueError:
        return defecto


def tope_mensual_usd() -> float:
    return _float_env("CONSULTAS_TOPE_USD_MES", 30.0)


def max_diarias_usuario() -> int:
    return int(_float_env("CONSULTAS_MAX_DIA_USUARIO", 40))


def _conn():
    global _tabla_ok
    conn = get_db_connection()
    if not _tabla_ok:
        with conn.cursor() as cur:
            cur.execute(DDL)
            for ddl in DDL_PROYECTOS:
                cur.execute(ddl)
        conn.commit()
        _tabla_ok = True
    return conn


def gasto_mes_usd() -> float:
    """Gasto real del mes en curso (las simulaciones no suman)."""
    conn = _conn()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT (SELECT COALESCE(SUM(costo_usd), 0) FROM consultas_ia "
                "        WHERE simulacion = 0 AND creado_at >= DATE_FORMAT(NOW(), '%%Y-%%m-01')) + "
                "       (SELECT COALESCE(SUM(costo_usd), 0) FROM consultas_proyecto_msg "
                "        WHERE creado_at >= DATE_FORMAT(NOW(), '%%Y-%%m-01')) AS t",
                (),  # con parámetros (aunque vacíos) PyMySQL convierte %% en %
            )
            r = cur.fetchone()
        return float(r["t"] if isinstance(r, dict) else r[0])
    finally:
        conn.close()


def consultas_hoy(usuario: str) -> int:
    conn = _conn()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT (SELECT COUNT(*) FROM consultas_ia WHERE usuario = %s AND creado_at >= CURDATE()) + "
                "       (SELECT COUNT(*) FROM consultas_proyecto_msg WHERE usuario = %s AND rol = 'user' "
                "        AND creado_at >= CURDATE()) AS n",
                (usuario, usuario),
            )
            r = cur.fetchone()
        return int(r["n"] if isinstance(r, dict) else r[0])
    finally:
        conn.close()


def guardar(usuario: str, pregunta: str, resultado: Optional[dict], error: Optional[str] = None) -> int:
    r = resultado or {}
    uso = r.get("uso") or {}
    conn = _conn()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO consultas_ia (usuario, pregunta, respuesta_md, pasos_json, modelo, simulacion,
                    tokens_entrada, tokens_salida, tokens_cache, costo_usd, segundos, error)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                """,
                (
                    usuario,
                    pregunta[:4000],
                    r.get("respuesta_md"),
                    json.dumps(r.get("pasos") or [], ensure_ascii=False, default=str),
                    r.get("modelo"),
                    1 if r.get("simulacion") else 0,
                    int(uso.get("input_tokens", 0)),
                    int(uso.get("output_tokens", 0)),
                    int(uso.get("cache_read_input_tokens", 0)) + int(uso.get("cache_creation_input_tokens", 0)),
                    float(r.get("costo_usd") or 0),
                    r.get("segundos"),
                    (error or "")[:500] or None,
                ),
            )
            nid = cur.lastrowid
        conn.commit()
        return int(nid)
    finally:
        conn.close()


def listar(usuario: Optional[str], limite: int = 25) -> List[dict]:
    """Historial (de un usuario, o de todos si usuario es None)."""
    conn = _conn()
    try:
        with conn.cursor() as cur:
            sql = (
                "SELECT id, usuario, pregunta, simulacion, costo_usd, creado_at, error "
                "FROM consultas_ia {} ORDER BY id DESC LIMIT %s"
            )
            if usuario:
                cur.execute(sql.format("WHERE usuario = %s"), (usuario, limite))
            else:
                cur.execute(sql.format(""), (limite,))
            return list(cur.fetchall())
    finally:
        conn.close()


def obtener(consulta_id: int) -> Optional[dict]:
    conn = _conn()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM consultas_ia WHERE id = %s", (consulta_id,))
            return cur.fetchone()
    finally:
        conn.close()
