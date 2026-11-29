import io
from datetime import datetime

from flask import Blueprint, render_template, session, redirect, url_for, request, jsonify, send_file
from utils.sheet_cache import (
    obtener_boletas_comercial,
    obtener_datos,
    forzar_actualizacion,
    obtener_fecha_actualizacion,
    obtener_dataframe_comercial_export_diagnostico,
)
from utils.filters import filtrar_dataframe
from utils.ventas_resumen import boletas_para_filtro, ticket_promedio
from utils.auth import login_requerido, permiso_modulo, permiso_alguno
from utils.db import get_db_connection
from services.ventas_horario_service import calcular_ventas_horario, listar_sucursales_horario
from services.promos_vs_individual_service import calcular_promos_vs_individual
import pandas as pd


def _ticket_promedio_desde_df(df_slice: pd.DataFrame) -> int:
    """
    Ticket promedio: por cada N_BOLETA se suma el NETO de todas las líneas (mismo comprobante repetido),
    luego el promedio de esos totales por documento. Misma lógica comercial / agrícola.
    """
    if df_slice is None or getattr(df_slice, "empty", True):
        return 0
    if "N_BOLETA" not in df_slice.columns or "NETO" not in df_slice.columns:
        return 0
    sub = df_slice.dropna(subset=["N_BOLETA"])
    if sub.empty:
        return 0
    por_doc = sub.groupby("N_BOLETA", dropna=False)["NETO"].sum()
    if por_doc.empty:
        return 0
    return int(por_doc.mean())


def _ticket(df_slice, boletas, familia, sucursal, filtro):
    """
    Ticket promedio del mismo recorte que df_slice.
    Con resumen de ventas (boletas no es None) se calcula desde las boletas por día con los
    mismos filtros (`filtro`: semana/año/desde/hasta); si no, agrupando líneas por N_BOLETA.
    """
    if boletas is None:
        return _ticket_promedio_desde_df(df_slice)
    if filtro is None:
        return 0
    b = filtrar_dataframe(
        boletas_para_filtro(boletas, familia),
        tipo="FAMILIA",
        valor=familia or "TODOS",
        sucursal=sucursal,
        **filtro,
    )
    return ticket_promedio(b)


dashboard_bp = Blueprint('dashboard', __name__)

@dashboard_bp.route("/dashboard")
@login_requerido
@permiso_modulo("dashboard")
def dashboard():
    if "usuario" not in session:
        return redirect(url_for("auth.login"))
    
    fecha_actualizacion = obtener_fecha_actualizacion("comercial")

    return render_template(
        "dashboard.html",
        usuario=session["usuario"],
        fecha_actualizacion=fecha_actualizacion,
    )

# ===========================
# RUTAS PARA CARGA DINÁMICA
# ===========================

@dashboard_bp.route("/api/sucursales")
@login_requerido
@permiso_modulo("dashboard")
def api_sucursales():
    empresa = request.args.get("empresa", "comercial")
    tabla = "ventas_comercial" if empresa == "comercial" else "ventas_agricola" if empresa == "agricola" else None
    if tabla:
        conn = get_db_connection()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    f"""
                    SELECT DISTINCT sucursal
                    FROM {tabla}
                    WHERE sucursal IS NOT NULL AND TRIM(sucursal) <> ''
                    ORDER BY sucursal
                    """
                )
                rows = cur.fetchall()
            return jsonify([str(r["sucursal"]) for r in rows if r.get("sucursal")])
        except Exception:
            pass
        finally:
            conn.close()

    # Fallback al cache de datos si falla consulta liviana
    df = obtener_datos(empresa, copiar=False)
    sucursales = sorted(df["SUCURSAL"].dropna().unique().tolist()) if "SUCURSAL" in df.columns else []
    return jsonify(sucursales)


@dashboard_bp.route("/api/dashboard-data")
@login_requerido
@permiso_modulo("dashboard")
def api_dashboard_data():
    empresa = request.args.get("empresa", "comercial")
    sucursal = request.args.get("sucursal")
    semana = request.args.get("semana")
    año = request.args.get("año")
    desde = request.args.get("desde")
    hasta = request.args.get("hasta")
    familia = request.args.get("familia")

    df = obtener_datos(empresa, copiar=False)
    boletas = obtener_boletas_comercial() if empresa == "comercial" else None
    filtro_actual = {"semana": semana, "año": año, "desde": desde, "hasta": hasta}
    filtro_ant = None  # mismo criterio que df_ant (None = sin periodo anterior)

    df_filtrado = filtrar_dataframe(
        df,
        tipo="FAMILIA",
        valor=familia or "TODOS",
        sucursal=sucursal,
        semana=semana,
        año=año,
        desde=desde,
        hasta=hasta
    )

    # Para gráfico de torta
    ventas_por_familia = (
        df_filtrado.groupby("FAMILIA")["NETO"]
        .sum()
        .sort_values(ascending=False)
        .reset_index()
    ) if not df_filtrado.empty else pd.DataFrame(columns=["FAMILIA", "NETO"])

    # `detalle_por_familia` recorría fila por fila todas las ventas del periodo y
    # ninguna pantalla lo usa (dashboard.js no lo lee). Se deja vacío por compatibilidad.
    detalle_por_familia = {}

    torta_data = [
        {"nombre": str(row["FAMILIA"]) if pd.notna(row["FAMILIA"]) else "SIN FAMILIA", "valor": int(row["NETO"])}
        for _, row in ventas_por_familia.iterrows()
    ]
    total_neto = int(df_filtrado["NETO"].sum()) if not df_filtrado.empty else 0
    cantidad_total = int(df_filtrado["CANTIDAD"].sum()) if not df_filtrado.empty else 0

    # =========================================================
    # NUEVA LÓGICA: COMPARATIVO Y TENDENCIA AÑO CONTRA AÑO
    # =========================================================
    total_neto_anterior = 0
    cantidad_anterior = 0
    df_ant = pd.DataFrame()
    etiqueta_anterior = "Año Anterior"
    etiqueta_actual = "Año Actual"
    año_referencia = None
    
    try:
        if desde and hasta:
            desde_dt = pd.to_datetime(desde)
            hasta_dt = pd.to_datetime(hasta)
            año_referencia = desde_dt.year
            # Restamos 364 días (52 semanas exactas) para alinear días de la semana
            desde_ant = (desde_dt - pd.Timedelta(days=364)).strftime("%Y-%m-%d")
            hasta_ant = (hasta_dt - pd.Timedelta(days=364)).strftime("%Y-%m-%d")
            
            filtro_ant = {"semana": None, "año": None, "desde": desde_ant, "hasta": hasta_ant}
            df_ant = filtrar_dataframe(df, tipo="FAMILIA", valor=familia or "TODOS", sucursal=sucursal, semana=None, año=None, desde=desde_ant, hasta=hasta_ant)
            total_neto_anterior = int(df_ant["NETO"].sum()) if not df_ant.empty else 0
            cantidad_anterior = int(df_ant["CANTIDAD"].sum()) if not df_ant.empty else 0
            
            etiqueta_actual = f"{desde_dt.strftime('%d/%m/%y')} - {hasta_dt.strftime('%d/%m/%y')}"
            etiqueta_anterior = f"{pd.to_datetime(desde_ant).strftime('%d/%m/%y')} - {pd.to_datetime(hasta_ant).strftime('%d/%m/%y')}"
            
        elif año and semana:
            año_referencia = int(año)
            año_ant_str = str(año_referencia - 1)
            filtro_ant = {"semana": semana, "año": año_ant_str, "desde": None, "hasta": None}
            df_ant = filtrar_dataframe(df, tipo="FAMILIA", valor=familia or "TODOS", sucursal=sucursal, semana=semana, año=año_ant_str, desde=None, hasta=None)
            total_neto_anterior = int(df_ant["NETO"].sum()) if not df_ant.empty else 0
            cantidad_anterior = int(df_ant["CANTIDAD"].sum()) if not df_ant.empty else 0
            
            etiqueta_actual = f"Sem {semana} ({año})"
            etiqueta_anterior = f"Sem {semana} ({año_ant_str})"
            
        elif año:
            año_referencia = int(año)
            año_ant_str = str(año_referencia - 1)
            filtro_ant = {"semana": None, "año": año_ant_str, "desde": None, "hasta": None}
            df_ant = filtrar_dataframe(df, tipo="FAMILIA", valor=familia or "TODOS", sucursal=sucursal, semana=None, año=año_ant_str, desde=None, hasta=None)
            total_neto_anterior = int(df_ant["NETO"].sum()) if not df_ant.empty else 0
            cantidad_anterior = int(df_ant["CANTIDAD"].sum()) if not df_ant.empty else 0
            
            etiqueta_actual = f"Año {año}"
            etiqueta_anterior = f"Año {año_ant_str}"
    except Exception as e:
        print(f"Error calculando periodo anterior: {e}")

    if not año_referencia:
        año_referencia = pd.Timestamp.now().year
    año_ant = año_referencia - 1

    tendencia_actual = [0]*12
    tendencia_anterior = [0]*12
    meses_abrev = ["Ene", "Feb", "Mar", "Abr", "May", "Jun", "Jul", "Ago", "Sep", "Oct", "Nov", "Dic"]
    
    df_hist = pd.DataFrame()
    try:
        df_hist = filtrar_dataframe(df, tipo="FAMILIA", valor=familia or "TODOS", sucursal=sucursal, semana=None, año=None, desde=None, hasta=None).copy()
        if not df_hist.empty and "FECHA" in df_hist.columns:
            df_hist["FECHA_DT"] = pd.to_datetime(df_hist["FECHA"], errors="coerce")
            df_hist_valid = df_hist.dropna(subset=["FECHA_DT"]).copy()
            df_hist_valid["MES"] = df_hist_valid["FECHA_DT"].dt.month
            df_hist_valid["AÑO_DT"] = df_hist_valid["FECHA_DT"].dt.year
            grouped = df_hist_valid.groupby(["AÑO_DT", "MES"])["NETO"].sum().reset_index()
            for mes in range(1, 13):
                tendencia_actual[mes - 1] = int(grouped[(grouped["AÑO_DT"] == año_referencia) & (grouped["MES"] == mes)]["NETO"].sum())
                tendencia_anterior[mes - 1] = int(grouped[(grouped["AÑO_DT"] == año_ant) & (grouped["MES"] == mes)]["NETO"].sum())
    except Exception as e:
        print(f"Error calculando tendencia: {e}")

    # =========================================================
    # NUEVOS CÁLCULOS: EMPANADAS, TICKET PROMEDIO, HISTÓRICOS
    # =========================================================
    empanadas_actual = int(df_filtrado[df_filtrado["FAMILIA"].astype(str).str.contains("EMPANADA", case=False, na=False)]["CANTIDAD"].sum()) if not df_filtrado.empty else 0
    empanadas_anterior = int(df_ant[df_ant["FAMILIA"].astype(str).str.contains("EMPANADA", case=False, na=False)]["CANTIDAD"].sum()) if not df_ant.empty else 0

    ticket_promedio_actual = _ticket(df_filtrado, boletas, familia, sucursal, filtro_actual)
    ticket_promedio_anterior = _ticket(df_ant, boletas, familia, sucursal, filtro_ant)

    semana_consultada = int(semana) if semana else pd.Timestamp.now().isocalendar()[1]
    rango_semanas = list(range(max(1, semana_consultada - 7), min(54, semana_consultada + 8)))
    
    tendencia_semanal = {"etiquetas": [f"Sem {s}" for s in rango_semanas], "actual": [0]*len(rango_semanas), "anterior": [0]*len(rango_semanas)}
    historico_semanal = {"años": [], "datos": []}
    historico_semanal_ticket = {"años": [], "datos": []}

    try:
        if not df_hist.empty and "AÑO" in df_hist.columns and "SEMANA" in df_hist.columns:
            ventas_por_semana = df_hist.groupby(["AÑO", "SEMANA"])["NETO"].sum().reset_index()
            
            for i, sem in enumerate(rango_semanas):
                tendencia_semanal["actual"][i] = int(ventas_por_semana[(ventas_por_semana["AÑO"] == año_referencia) & (ventas_por_semana["SEMANA"] == sem)]["NETO"].sum())
                tendencia_semanal["anterior"][i] = int(ventas_por_semana[(ventas_por_semana["AÑO"] == año_ant) & (ventas_por_semana["SEMANA"] == sem)]["NETO"].sum())

            años_disponibles = sorted(df_hist["AÑO"].dropna().unique().astype(int).tolist())
            historico_semanal["años"] = [str(a) for a in años_disponibles]
            historico_semanal_ticket["años"] = [str(a) for a in años_disponibles]

            sem_hist = pd.to_numeric(df_hist["SEMANA"], errors="coerce").fillna(-1).astype(int)
            anio_hist = pd.to_numeric(df_hist["AÑO"], errors="coerce").fillna(-1).astype(int)
            df_hist_lineas = df_hist.assign(_SEM=sem_hist, _ANIO=anio_hist)
            ticket_sem = None  # con resumen: ticket por (año, semana) desde boletas por día
            if boletas is not None:
                b_hist = filtrar_dataframe(
                    boletas_para_filtro(boletas, familia), tipo="FAMILIA", valor=familia or "TODOS",
                    sucursal=sucursal, semana=None, año=None, desde=None, hasta=None,
                )
                ticket_sem = {}
                if not b_hist.empty:
                    g = b_hist.assign(
                        _SEM=pd.to_numeric(b_hist["SEMANA"], errors="coerce").fillna(-1).astype(int),
                        _ANIO=pd.to_numeric(b_hist["AÑO"], errors="coerce").fillna(-1).astype(int),
                    ).groupby(["_ANIO", "_SEM"])[["NETO", "BOLETAS"]].sum()
                    for (a_, s_), r_ in g.iterrows():
                        n_ = int(r_["BOLETAS"])
                        ticket_sem[(int(a_), int(s_))] = int(float(r_["NETO"]) / n_) if n_ > 0 else 0

            for sem in range(1, 54):
                fila = {"semana": sem}
                fila_t = {"semana": sem}
                for anio in años_disponibles:
                    sub_sem = None
                    if ticket_sem is None:  # solo con líneas: recorte de la semana para el ticket
                        mask = (df_hist_lineas["_SEM"] == sem) & (df_hist_lineas["_ANIO"] == anio)
                        sub_sem = df_hist_lineas.loc[mask]
                    fila[str(anio)] = int(
                        ventas_por_semana[
                            (ventas_por_semana["SEMANA"] == sem) & (ventas_por_semana["AÑO"] == anio)
                        ]["NETO"].sum()
                    )
                    fila_t[str(anio)] = (
                        ticket_sem.get((int(anio), sem), 0) if ticket_sem is not None
                        else _ticket_promedio_desde_df(sub_sem)
                    )
                historico_semanal["datos"].append(fila)
                historico_semanal_ticket["datos"].append(fila_t)
    except Exception as e:
        print(f"Error calculando tendencia/histórico semanal: {e}")

    # =========================================================
    # ANÁLISIS AVANZADO: SUCURSALES Y TOP/BOTTOM PRODUCTOS
    # =========================================================
    ranking_sucursales = []
    top_estrellas = []
    top_alertas = []
    top_productos_cantidad = []  # antes quedaba sin definir si el periodo no tenía ventas → error 500

    if empresa == "agricola":
        # Para agrícola, mostrar las últimas 5 semanas en lugar de sucursales
        if not df.empty and "FECHA" in df.columns:
            if not df_filtrado.empty and "FECHA" in df_filtrado.columns:
                fecha_ref = df_filtrado["FECHA"].max()
            elif hasta:
                fecha_ref = pd.to_datetime(hasta, errors="coerce")
            else:
                fecha_ref = pd.Timestamp.now()
            
            if pd.notna(fecha_ref):
                df_hist = df[df["FECHA"] <= fecha_ref].copy()
                if not df_hist.empty and "AÑO" in df_hist.columns and "SEMANA" in df_hist.columns:
                    df_hist = df_hist.dropna(subset=["AÑO", "SEMANA"])
                    df_hist["YW"] = df_hist["AÑO"].astype(int).astype(str) + "-" + df_hist["SEMANA"].astype(int).astype(str).str.zfill(2)
                    rank_df = df_hist.groupby("YW").agg({"NETO": "sum", "SEMANA": "first", "AÑO": "first"}).sort_index(ascending=False).head(5)
                    rank_df = rank_df.sort_index(ascending=True)
                    ranking_sucursales = [{"sucursal": f"Sem {int(row['SEMANA'])} ({int(row['AÑO'])})", "neto": int(row["NETO"])} for _, row in rank_df.iterrows()]
    elif not df_filtrado.empty:
        if not sucursal or sucursal == "TODAS":
            rank_df = df_filtrado.groupby("SUCURSAL")["NETO"].sum().sort_values(ascending=True)
            ranking_sucursales = [{"sucursal": str(k), "neto": int(v)} for k, v in rank_df.items()]

    if not df_filtrado.empty:
        if not df_ant.empty:
            curr_prod = df_filtrado.groupby("DESCRIPCION").agg({"NETO": "sum", "CANTIDAD": "sum"}).reset_index().rename(columns={"NETO": "neto_actual", "CANTIDAD": "cantidad_actual"})
            prev_prod = df_ant.groupby("DESCRIPCION").agg({"NETO": "sum", "CANTIDAD": "sum"}).reset_index().rename(columns={"NETO": "neto_anterior", "CANTIDAD": "cantidad_anterior"})
            merged = pd.merge(curr_prod, prev_prod, on="DESCRIPCION", how="outer").fillna(0)
            merged["variacion"] = merged["neto_actual"] - merged["neto_anterior"]
            
            # Top 5 Crecimientos (Variación positiva)
            estrellas = merged.sort_values(by="variacion", ascending=False).head(5)
            estrellas = estrellas[estrellas["variacion"] > 0]
            top_estrellas = estrellas.to_dict(orient="records")
            
            # Top 5 Caídas (Variación negativa)
            alertas = merged.sort_values(by="variacion", ascending=True).head(5)
            alertas = alertas[alertas["variacion"] < 0]
            top_alertas = alertas.to_dict(orient="records")
            
            # Top 10 por Cantidad Vendida para el Carrusel
            top_qty = merged.sort_values(by="cantidad_actual", ascending=False).head(10)
            top_productos_cantidad = top_qty[["DESCRIPCION", "cantidad_actual", "cantidad_anterior"]].to_dict(orient="records")
        else:
            # Si no hay año anterior, solo mostramos los más vendidos
            curr_prod = df_filtrado.groupby("DESCRIPCION").agg({"NETO": "sum", "CANTIDAD": "sum"}).sort_values(by="NETO", ascending=False).reset_index().rename(columns={"NETO": "neto_actual", "CANTIDAD": "cantidad_actual"})
            top_estrellas = [{"DESCRIPCION": str(row["DESCRIPCION"]), "neto_actual": float(row["neto_actual"]), "variacion": 0} for _, row in curr_prod.head(5).iterrows()]
            
            top_qty = curr_prod.sort_values(by="cantidad_actual", ascending=False).head(10)
            top_productos_cantidad = [{"DESCRIPCION": str(row["DESCRIPCION"]), "cantidad_actual": float(row["cantidad_actual"]), "cantidad_anterior": 0} for _, row in top_qty.iterrows()]


    return jsonify({
        "ventas_por_familia": torta_data,
        "detalle_por_familia": detalle_por_familia,
        "ventas_familia_raw": ventas_por_familia.to_dict(orient="records") if not ventas_por_familia.empty else [],
        "total_neto": total_neto,
        "kpis": {
            "neto_actual": total_neto, "neto_anterior": total_neto_anterior,
            "cantidad_actual": cantidad_total, "cantidad_anterior": cantidad_anterior,
            "empanadas_actual": empanadas_actual, "empanadas_anterior": empanadas_anterior,
            "ticket_promedio_actual": ticket_promedio_actual, "ticket_promedio_anterior": ticket_promedio_anterior,
            "top_productos_cantidad": top_productos_cantidad
        },
        "analisis_avanzado": {
            "ranking_sucursales": ranking_sucursales,
            "estrellas": top_estrellas,
            "alertas": top_alertas
        },
        "comparativo_periodo": {
            "etiquetas": [etiqueta_anterior, etiqueta_actual],
            "valores": [total_neto_anterior, total_neto]
        },
        "tendencia": {
            "etiquetas": meses_abrev,
            "actual": tendencia_actual,
            "anterior": tendencia_anterior
        },
        "tendencia_semanal": tendencia_semanal,
        "historico_semanal": historico_semanal,
        "historico_semanal_ticket": historico_semanal_ticket,
    })


@dashboard_bp.route("/api/dashboard-productos")
@login_requerido
@permiso_modulo("dashboard")
def api_dashboard_productos():
    empresa = request.args.get("empresa", "comercial")
    sucursal = request.args.get("sucursal")
    semana = request.args.get("semana")
    año = request.args.get("año")
    desde = request.args.get("desde")
    hasta = request.args.get("hasta")
    familia = request.args.get("familia")

    df = obtener_datos(empresa, copiar=False)

    df_filtrado = filtrar_dataframe(
        df,
        tipo="FAMILIA",
        valor=familia or "TODOS",
        sucursal=sucursal,
        semana=semana,
        año=año,
        desde=desde,
        hasta=hasta
    )

    productos = (
        df_filtrado.groupby("DESCRIPCION")
        .agg({"NETO": "sum", "CANTIDAD": "sum"})
        .sort_values(by="NETO", ascending=False)
        .reset_index()
    )

    data = [
        {
            "descripcion": row["DESCRIPCION"],
            "neto": int(row["NETO"]),
            "cantidad": int(row["CANTIDAD"])
        }
        for _, row in productos.iterrows()
    ]
    return jsonify(data)

def _param_vacio_a_none(val):
    if val is None or val == "":
        return None
    return val


@dashboard_bp.route("/api/dashboard-export-origen")
@login_requerido
@permiso_modulo("ventas")
def api_dashboard_export_origen():
    """
    Excel: líneas comerciales con columnas de diagnóstico (misma lógica NETO que el Dashboard).
    Respeta filtros actuales: sucursal, semana+año, desde/hasta, familia.
    """
    empresa = request.args.get("empresa", "comercial")
    if empresa != "comercial":
        return jsonify({"ok": False, "error": "Export detallado solo para Huente Comercial."}), 400

    df = obtener_dataframe_comercial_export_diagnostico()
    if df.empty:
        return "No hay datos en ventas_comercial para exportar.", 404

    familia = _param_vacio_a_none(request.args.get("familia")) or "TODOS"
    sucursal = _param_vacio_a_none(request.args.get("sucursal"))
    semana = _param_vacio_a_none(request.args.get("semana"))
    año = _param_vacio_a_none(request.args.get("año"))
    desde = _param_vacio_a_none(request.args.get("desde"))
    hasta = _param_vacio_a_none(request.args.get("hasta"))

    if semana is not None:
        try:
            semana = int(semana)
        except (TypeError, ValueError):
            semana = None
    if año is not None:
        try:
            año = int(año)
        except (TypeError, ValueError):
            año = None

    df_filtrado = filtrar_dataframe(
        df,
        tipo="FAMILIA",
        valor=familia,
        sucursal=sucursal,
        semana=semana,
        año=año,
        desde=desde,
        hasta=hasta,
    )

    rename_cols = {
        "SUB_RENGL": "SUB_RENGL_en_BD",
        "_d_bruto_cant_x_precio": "Bruto_ref_LISTA_x_cant",
        "_d_bruto_final_iva": "Bruto_final_usado_con_IVA",
        "_d_flag_queso_pieza_kg": "Flag_queso_pieza_kg",
        "_d_flag_empanada_cruda_precio_fact": "Flag_empanada_cruda_usa_PRECIO",
        "_d_ratio_bruto_vs_sub_rengl": "Ratio_bruto_vs_SUB_RENGL",
        "_d_sin_iva_despacho_web": "Flag_sin_IVA_DESPACHO_WEB",
        "_d_neto_solo_sub_rengl_div_119": "NETO_ref_SUB_RENGL_Ajust_ref",
        "_d_descripcion_articulo_bd": "Descripcion_articulo_en_BD",
    }
    out = df_filtrado.rename(columns={k: v for k, v in rename_cols.items() if k in df_filtrado.columns})

    pref = [
        "FECHA",
        "AÑO",
        "SEMANA",
        "SUCURSAL",
        "FAMILIA",
        "N_BOLETA",
        "DESCRIPCION",
        "Descripcion_articulo_en_BD",
        "CANTIDAD",
        "PRECIO",
        "PRECIO_LIS",
        "SUB_RENGL_en_BD",
        "Bruto_ref_LISTA_x_cant",
        "Bruto_final_usado_con_IVA",
        "NETO",
        "NETO_ref_SUB_RENGL_Ajust_ref",
        "Flag_queso_pieza_kg",
        "Flag_empanada_cruda_usa_PRECIO",
        "Ratio_bruto_vs_SUB_RENGL",
        "Flag_sin_IVA_DESPACHO_WEB",
    ]
    first = [c for c in pref if c in out.columns]
    rest = [c for c in out.columns if c not in first]
    out = out[first + rest]

    leyenda = pd.DataFrame(
        {
            "Campo": [
                "(Nota) Familia Promoción",
                "NETO",
                "Bruto_ref_LISTA_x_cant",
                "Bruto_final_usado_con_IVA",
                "SUB_RENGL_en_BD",
                "NETO_ref_SUB_RENGL_Ajust_ref",
                "Flag_sin_IVA_DESPACHO_WEB",
                "Flags 0/1 (queso / empanadas)",
                "Descripcion_articulo_en_BD",
                "Ratio_bruto_vs_SUB_RENGL",
                "Filtros",
            ],
            "Significado": [
                "No se exportan ni suman líneas cuya FAMILIA contiene 'Promoción' (evita duplicar valor).",
                "Bruto_final / 1,19; sólo DESPACHO WEB (sin IVA en BD) → NETO = bruto línea sin /1,19.",
                "Referencia: CANTIDAD × PRECIO_LIS (sin aplicar la excepción de empanada cruda a PRECIO).",
                "Bruto usado para el NETO: en general lista × cant; empanadas crudas docs. abajo usan precio × cant.",
                "SUB_RENGL en base (POS / importación). No gobierna el neto del dashboard (solo referencia / ratio).",
                "SUB_RENGL/1,19; DESPACHO WEB = SUB_RENGL tal cual.",
                "1 = línea DESPACHO WEB (no se divide el neto por 1,19).",
                "Flag_queso: QUESO PIEZA (KG) con lista si existe. Flag_empanada: MEDIA o DOCENA EMPANADA CRUDA → usa PRECIO.",
                "Texto orig. en MySQL (Web, POS docena, etc.) cuando DESCRIPCION unificada es «EMPANADA DE QUESO CRUDA».",
                "Bruto_final / SUB_RENGL (útil para cotejar con POS; vacío si SUB_RENGL = 0).",
                "Mismos filtros que el Dashboard (sucursal, semana+año o fechas, familia).",
            ],
        }
    )

    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as writer:
        out.to_excel(writer, sheet_name="Lineas", index=False)
        leyenda.to_excel(writer, sheet_name="Como_leer", index=False)
    buf.seek(0)

    nombre = f"dashboard_origen_comercial_{datetime.now().strftime('%Y%m%d_%H%M')}.xlsx"
    return send_file(
        buf,
        as_attachment=True,
        download_name=nombre,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


@dashboard_bp.route("/api/latest-date-info")
@login_requerido
@permiso_alguno("dashboard", "dashboard.horario", "dashboard.promos")
def api_latest_date_info():
    empresa = request.args.get("empresa", "comercial")
    tabla = "ventas_comercial" if empresa == "comercial" else "ventas_agricola" if empresa == "agricola" else None

    # Camino rápido: sólo MAX(fecha) directo en DB (sin cargar dataframe completo).
    if tabla:
        conn = get_db_connection()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    f"""
                    SELECT MAX(fecha) AS fecha_max
                    FROM {tabla}
                    WHERE UPPER(TRIM(estado)) IN ('COBRADO', 'COBRADA', 'DESPACH./COBRADA')
                      AND fecha IS NOT NULL
                    """
                )
                row = cur.fetchone()
            fecha_mas_reciente = row.get("fecha_max") if row else None
            if pd.notna(fecha_mas_reciente):
                if not isinstance(fecha_mas_reciente, datetime):
                    fecha_mas_reciente = pd.to_datetime(fecha_mas_reciente, errors="coerce")
                if pd.notna(fecha_mas_reciente):
                    return jsonify(
                        {
                            "año": int(fecha_mas_reciente.year),
                            "semana": int(fecha_mas_reciente.isocalendar().week),
                        }
                    )
        except Exception:
            pass
        finally:
            conn.close()

    try:
        df = obtener_datos(empresa, copiar=False)
        if not df.empty and "FECHA" in df.columns:
            fecha_mas_reciente = df["FECHA"].max()
            if pd.notna(fecha_mas_reciente):
                año = fecha_mas_reciente.year
                semana = fecha_mas_reciente.isocalendar().week
                return jsonify({"año": año, "semana": semana})
    except Exception:
        pass
    hoy = datetime.now()
    return jsonify({"año": hoy.year, "semana": hoy.isocalendar().week})


# ===========================
# VENTAS POR HORARIO
# ===========================

@dashboard_bp.route("/dashboard/ventas-horario")
@login_requerido
@permiso_modulo("dashboard.horario")
def ventas_horario():
    fecha_actualizacion = obtener_fecha_actualizacion("comercial")
    return render_template(
        "dashboard_ventas_horario.html",
        usuario=session.get("usuario"),
        fecha_actualizacion=fecha_actualizacion,
    )


@dashboard_bp.route("/api/dashboard-ventas-horario")
@login_requerido
@permiso_modulo("dashboard.horario")
def api_dashboard_ventas_horario():
    empresa = request.args.get("empresa", "comercial")
    sucursal = request.args.get("sucursal") or None
    semana = request.args.get("semana")
    año = request.args.get("año")
    desde = request.args.get("desde") or None
    hasta = request.args.get("hasta") or None

    if semana == "":
        semana = None
    if año == "":
        año = None
    if desde == "":
        desde = None
    if hasta == "":
        hasta = None

    if empresa == "comercial" and not sucursal:
        return jsonify({"error": "Selecciona una sucursal"}), 400

    if not ((desde and hasta) or (semana and año)):
        return jsonify({"error": "Indica rango Desde/Hasta o Semana+Año"}), 400

    data = calcular_ventas_horario(
        empresa=empresa,
        sucursal=sucursal or "TODAS",
        desde=desde,
        hasta=hasta,
        semana=semana,
        año=año,
    )
    return jsonify(data)


@dashboard_bp.route("/api/sucursales-horario")
@login_requerido
@permiso_alguno("dashboard.horario", "dashboard.promos")
def api_sucursales_horario():
    empresa = request.args.get("empresa", "comercial")
    return jsonify(listar_sucursales_horario(empresa))


@dashboard_bp.route("/dashboard/promos")
@login_requerido
@permiso_modulo("dashboard.promos")
def dashboard_promos():
    fecha_actualizacion = obtener_fecha_actualizacion("comercial")
    return render_template(
        "dashboard_promos.html",
        usuario=session.get("usuario"),
        fecha_actualizacion=fecha_actualizacion,
    )


@dashboard_bp.route("/api/dashboard-promos")
@login_requerido
@permiso_modulo("dashboard.promos")
def api_dashboard_promos():
    sucursal = request.args.get("sucursal") or None
    semana = request.args.get("semana")
    año = request.args.get("año")
    desde = request.args.get("desde") or None
    hasta = request.args.get("hasta") or None

    if semana == "":
        semana = None
    if año == "":
        año = None
    if desde == "":
        desde = None
    if hasta == "":
        hasta = None

    if not sucursal:
        return jsonify({"error": "Selecciona una sucursal"}), 400

    if not ((desde and hasta) or (semana and año)):
        return jsonify({"error": "Indica rango Desde/Hasta o Semana+Año"}), 400

    data = calcular_promos_vs_individual(
        sucursal=sucursal,
        desde=desde,
        hasta=hasta,
        semana=semana,
        año=año,
    )
    return jsonify(data)