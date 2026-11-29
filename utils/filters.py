import pandas as pd


def filtrar_dataframe(df, tipo, valor, sucursal, semana, año, desde, hasta):
    """Filtra ventas por familia/producto, sucursal y periodo.

    Rendimiento: antes copiaba la tabla completa (~550k filas) y re-convertía
    FECHA en cada llamada. Ahora arma una sola máscara sobre el DataFrame
    original y copia solo las filas que quedan. Mismo resultado.
    """
    # Asegurar que FECHA sea datetime (en caché ya lo es; solo convierte si no)
    if "FECHA" in df.columns and not pd.api.types.is_datetime64_any_dtype(df["FECHA"]):
        df = df.copy()
        df["FECHA"] = pd.to_datetime(df["FECHA"], errors="coerce")

    mask = None

    def _y(cond):
        nonlocal mask
        mask = cond if mask is None else (mask & cond)

    # Filtro por tipo
    if tipo == "FAMILIA" and valor != "TODOS":
        _y(df["FAMILIA"] == valor)
    elif tipo == "DESCRIPCION" and valor != "TODOS":
        _y(df["DESCRIPCION"] == valor)

    # Filtro por sucursal
    if sucursal and sucursal != "TODAS":
        _y(df["SUCURSAL"] == sucursal)

    # Filtro por rango de fechas
    if desde and hasta:
        try:
            desde_dt = pd.to_datetime(desde, errors="coerce")
            hasta_dt = pd.to_datetime(hasta, errors="coerce")
            _y((df["FECHA"] >= desde_dt) & (df["FECHA"] <= hasta_dt))
        except Exception:
            return pd.DataFrame()

    # Solo aplicar semana y año si NO hay filtro por fechas
    elif semana and año:
        try:
            _y((df["SEMANA"] == int(semana)) & (df["AÑO"] == int(año)))
        except Exception:
            return pd.DataFrame()

    if mask is None:
        return df.copy()
    return df[mask].copy()
