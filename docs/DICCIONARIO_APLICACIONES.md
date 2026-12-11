# Diccionario de aplicaciones — Huente cPanel

**Para qué sirve:** descripción de **cómo funciona cada módulo hoy** (objetivo, rutas, datos, reglas, permisos, archivos).  
**No es changelog:** ver [`BITACORA.md`](BITACORA.md).  
**Cómo trabajar / deploy:** ver [`RESUMEN_OPERATIVO.md`](RESUMEN_OPERATIVO.md).

**Obligatorio:** al crear un módulo nuevo o una pieza grande, agregar aquí una sección con el mismo nivel de detalle (objetivo, rutas, datos, reglas, archivos).

---

## Índice

1. [Arquitectura y piezas transversales](#1-arquitectura-y-piezas-transversales)
2. [Auth y Centro de Accesos](#2-auth-y-centro-de-accesos)
3. [Dashboard](#3-dashboard)
4. [Ventas](#4-ventas)
5. [Precios](#5-precios)
6. [Seremi](#6-seremi)
7. [Contabilidad / Gestión](#7-contabilidad--gestión)
8. [Costeo](#8-costeo)
9. [Finanzas](#9-finanzas)
10. [Sucursales](#10-sucursales)
11. [Configuración](#11-configuración)
12. [Arqueo de caja](#12-arqueo-de-caja)
13. [DespachoWeb](#13-despachoweb)
14. [Fábrica (empanadas)](#14-fábrica-empanadas)
15. [Fábrica Papaya](#15-fábrica-papaya)
16. [Buk (RRHH + Asistencia)](#16-buk-rrhh--asistencia)
17. [Reglas NETO y presentación comercial](#17-reglas-neto-y-presentación-comercial)
18. [Cachés y `/refresh`](#18-cachés-y-refresh)
19. [Drive vía Apps Script (archivos / fotos)](#19-drive-vía-apps-script-archivos--fotos)
20. [Fondos por Rendir (FxR)](#20-fondos-por-rendir-fxr)
21. [Reportería](#21-reportería)
22. [Fidelización](#22-fidelización)
23. [Consultas IA](#23-consultas-ia)

---

## 1. Arquitectura y piezas transversales

| Pieza | Rol |
|--------|-----|
| `app.py` | Flask app, blueprints, filtros Jinja (`dinero`, `metrico`, `ddmmaaaa`), `/refresh` |
| `routes/*_routes.py` | Endpoints por dominio |
| `utils/`, `services/` | Negocio, APIs externas, helpers |
| `templates/`, `static/` | UI |
| `utils/db.py` + `utils/env_config.py` | MySQL y variables `.env` |
| `utils/sheet_cache.py` | Ventas comercial/agrícola desde BD, NETO/presentación, caché proceso |
| `utils/filters.py` | `filtrar_dataframe` (sucursal, semana, año, fechas, familia) |
| `utils/ventas_excel_import.py` | Excel/CSV → `ventas_*` + `cargas_*` |
| `utils/formato_dinero.py` + `static/js/formato_huente.js` | Presentación CLP / métricos |
| `utils/secret_key.py` | `SECRET_KEY` env o `instance/flask_secret_key` |

---

## 2. Auth y Centro de Accesos

**Auth (`auth`)**

- Login local: email + password (hash Werkzeug) en `usuarios_huente`.
- Rutas: `/`, `/login`, `/logout` (`routes/auth_routes.py`).
- Sesión: `usuario`, `rol`, `sucursal_id`; lifetime ~45 min sin uso. Excepción: rol `despacho` (repartidores) 12 h (`utils/sesion_roles.py`, `SESION_DESPACHO_HORAS`).
- Rate-limit de fallos: `utils/login_rate_limit.py`.
- Decoradores: `@login_requerido`, `@permiso_modulo` (`utils/auth.py`).
- Bypass login **solo** con `ALLOW_DEV_LOGIN=1` en `.env` local (nunca por `Host`).

**Centro de Accesos (`config` / accesos)**

- UI: `/config/accesos` — pestañas Correos por rol, Secciones por rol, Página de inicio.
- Catálogo árbol: `utils/permisos_catalogo.py` (padre implica hijos).
- Persistencia: `data/roles_config.json` vía `utils/roles_config.py` (mtime + recarga).
- Login usa `obtener_ruta_inicio_rol()`; menú `base.html` usa `tiene_seccion()` / `tiene_permiso()`.
- `/config/permisos` y `/config/usuarios_pizarra` redirigen a accesos.
- Deploy: carpeta `data/` escribible en hosting para guardar desde la UI.

---

## 3. Dashboard

**Permisos:** `dashboard` (padre); hijos `dashboard.horario`, `dashboard.promos`.

### 3.1 KPIs ventas

- Ruta UI: dashboard principal; APIs en `routes/dashboard_routes.py` (`/api/dashboard-data`, productos, `latest-date-info`, `sucursales`).
- Filtros: empresa, sucursal, semana/año o desde/hasta → solo con **Aplicar filtros**.
- Ticket promedio: por `N_BOLETA` (neto por comprobante).
- `latest-date-info` / `sucursales`: SQL liviano (`MAX(fecha)` / `DISTINCT sucursal`); fallback a `obtener_datos`.
- Archivos: `templates/dashboard.html`, `static/js/dashboard.js` (subir `?v=`).

### 3.2 Ventas por horario

- Rutas: `/dashboard/ventas-horario`, `/api/dashboard-ventas-horario`, `/api/sucursales-horario`.
- Lógica: `services/ventas_horario_service.py` — neto por `hora_pedid`; agrícola con canal desde `des_client`.
- UI: comparar 7 días o detalle un día; `templates/dashboard_ventas_horario.html`, `static/js/dashboard_ventas_horario.js`.

### 3.3 Promoción vs Individual

- Rutas: `/dashboard/promos`, `/api/dashboard-promos`.
- **Por qué aparte:** el pipeline KPI excluye rubro `PROMOCIÓN`; este módulo sí la lee.
- Unidades: packs promo × receta (`RECETAS_PROMO` en `services/promos_vs_individual_service.py`); individual = total − promo.
- KPIs: % boletas con promo, ticket con/sin, precio efectivo, packs/día, mix, acompañamiento; simulador what-if en cliente.
- Archivos: `templates/dashboard_promos.html`, `static/js/dashboard_promos.js`.

---

## 4. Ventas

- Análisis / export Excel: `routes/ventas_routes.py`.
- **Histórico de productos:** `/ventas/historico`; APIs `/api/historico-resumen`, `/api/historico-producto`.
  - Comparación año actual vs anterior por **mismas semanas** (cards, KPIs, totales).
  - Tabla mensual: mes en curso recortado a mismas semanas; futuros con tooltip proyección.
  - Gráficos semanales: año anterior completo como referencia visual.
  - UI: `templates/ventas_historico.html`, `static/js/ventas_historico.js` (caché en memoria + `?v=`).

---

## 5. Precios

- Mantenedor listas/matriz de precios (`precios` blueprint / JSON según implementación en `routes/precios_routes.py` y config asociada).
- Presentación montos con reglas de proyecto (`|dinero` / `HuenteFmt`).

---

## 6. Seremi

**Objetivo:** controles sanitarios desde Google Sheets CSV (`utils/sheet_cache.py`). Temperaturas (equipos y productos) se leen desde la base de Huente Locales (§ 6b).

- Vistas + prints: `routes/seremi_routes.py`, `templates/seremi/*.html`, `templates/seremi/print_*.html`.
- Filtros mensuales: sucursal + mes + año (`?año=` / `?anio=`). Default año: actual con datos o más reciente; años &lt; 2010 ignorados.
- Grillas día 1…N con `calendar.monthrange`.
- **Temperatura equipos:** lista maestra desde CSV `equipos_info`; solo filas con `Activo=TRUE`. Inactivos no se muestran aunque tengan lecturas; activos sin lecturas en el mes aparecen con grilla vacía. Vista e impresión comparten la misma regla.
- Cambio aceite: filtro mes+año; últimos 20 del período.

---

## 6b. Huente Locales (app de los locales)

**Objetivo:** reemplazar de a poco la app AppSheet «Huentelauquen_Locales» (planilla Google del mismo nombre). Menú de íconos como AppSheet; cada módulo se habilita al construirse. **Base:** `/locales` (`locales_bp`). **Permisos:** `locales` → `locales.temperatura` (registrar), `locales.config` (equipos, rangos, responsables, sincronizar).

| Pantalla | Ruta | Qué hace |
|----------|------|----------|
| Menú | `GET /locales/` | Sucursal del usuario (`session.sucursal_id`, fija: no puede ver otra). Sin sucursal: selector solo con permiso `locales.config`; un local sin sucursal ve un aviso y nada más, aviso de lo pendiente del turno, íconos: Control sanitario (Temperatura, Productos, Personal, Sanitización) y Cocina y local (Cambio aceite, Calidad aceite, Mantenciones, Recepción, Cambio de turno). Los no construidos salen en gris «Pronto». |
| Temperaturas | `GET/POST /locales/temperatura?turno=` | Un formulario por turno con todos los equipos y productos activos. Turnos: apertura (<14 h), tarde (14–19 h), cierre (≥19 h). Verde/rojo según el rango del punto; fuera de rango pide acción correctiva (recomendada: si falta, guarda igual y lo avisa); botón ± para negativos (el teclado numérico del celular no trae el signo menos); borrador en el dispositivo (`localStorage`) para no perder lo escrito si se recarga o cambia de pestaña; sin responsable no envía; rechaza valores imposibles (<−40 o >60). Volver a guardar el mismo turno corrige (no duplica). Jefatura (`locales.config`) puede corregir hasta 7 días atrás. |
| Corregir registros | `GET/POST /locales/registros?fecha=` | Jefatura (`locales.config`): todas las lecturas del día (web y AppSheet) por turno; corregir temperatura (recalcula fuera de rango), acción y responsable, o «Excluir»/«Restaurar» (marca `dudoso`, sale de informes y avance; no se borra). Guarda `editado_por` / `editado_at`. |
| Temperaturas faltantes | `GET/POST /locales/faltantes?dias=30\|60\|90&sucursal=&clase=` · `GET /locales/faltantes/excel` | Jefatura (`locales.config`). Espacio = punto activo × día × turno (hasta ayer); cubierto si hay al menos una lectura válida de cualquier origen. Resumen por sucursal (% cumplimiento, faltantes por turno, 3 puntos con más faltas) y Excel con una fila por toma faltante (columnas: Sucursal, Código, Equipo / producto, Tipo, Rango °C, Fecha, Turno, Temperatura °C, Hora (opcional), Acción correctiva, Responsable). **Carga masiva:** el mismo Excel con Temperatura completada se sube por POST; se lee en memoria (no se guarda), se valida todo (código, fecha anterior a hoy y < 1 año, turno, temperatura, hora, repetidos) y es todo o nada; graba con origen `carga` sin sobrescribir espacios ya registrados (`utils/locales_faltantes.py`). Hora por defecto según turno: 12:00 / 16:30 / 20:30. |
| Configuración | `GET/POST /locales/configuracion` | Nombre, rango y activo de cada equipo/producto; agregar puntos; responsables por sucursal (lista a mano); botón «Traer registros de AppSheet». |

**Datos (se crean solos, `utils/locales_db.py`):** `loc_punto` (catálogo por sucursal: clase equipo/producto, tipo, rango), `loc_responsable`, `loc_temp_lectura` (punto, fecha, turno, hora, temperatura, fuera_rango, acción, responsable, usuario, origen web/appsheet, dudoso, clave única). Rangos (30/11/2026): refrigeración 0–8 °C, bebidas 0–8 °C, congelado −25 a −15 °C, productos 0–8 °C. Excepción: COS002, EGA001, EM007, VM002 y EM004 (refrigerados con lecturas bajo cero) siguen en 0–5 °C hasta definir su rango. Respaldo del catálogo antes del cambio: tabla `loc_punto_respaldo_20261130`.

**Convivencia con AppSheet (`utils/locales_sync.py`):** importa las hojas Temperatura y Temperatura_Productos (CSV publicados) a `loc_temp_lectura`, sin duplicar (clave hash). Normaliza «Viña» → Viña del Mar y espacios; descarta fechas < 2025; marca dudosas las imposibles. Corre como máximo cada 20 min al abrir los informes SEREMI de temperaturas, o con el botón de Configuración.

**SEREMI:** temperatura equipos/productos y el catálogo de equipos se leen desde la base (`utils/locales_seremi.py`, mismas columnas que el CSV). `SEREMI_TEMPERATURAS=sheet` vuelve a la planilla.

**Archivos:** `routes/locales_routes.py`, `utils/locales_db.py`, `utils/locales_sync.py`, `utils/locales_seremi.py`, `templates/locales/*`, `static/css/locales.css`, `static/js/locales.js` (usa la base móvil de `templates/entregas/_base.html`).

---

## 7. Contabilidad / Gestión

Blueprint `contab` — `routes/contab_routes.py`.

| Vista | Ruta / notas |
|-------|----------------|
| Dashboard gestión | `/contab/dashboard_gestion` — KPIs alineados a EERR; resumen % s/ ventas; ranking CC; drill-down cards (serie YoY) |
| Vista mensual | `/contab/informe_gerencial` — tooltips % s/ ventas |
| Comparativo | comparativo gestión |
| Acumulado | `/contab/acumulado_gestion` — rango de meses + mismo rango año anterior |
| Macros P&amp;L | `/contab/macros_gestion` + `macros_gestion.json` opcional (`activo: false` → comportamiento previo) |
| Otros | mayor, clasificaciones, rentabilidad gerencia, etc. |
| Prorrateos | `/contab/prorrateos` — periodo predeterminado = mes más reciente del mayor. Serv. Generales: copiar mes anterior. Comisiones: mix Arqueo (`% de este tipo`; Mercado Pago = Redelcom) con **Configurar** manual del mes (manda sobre Arqueo). |

**Estructura compartida:** `utils/gestion_estructura.py` — `ESTRUCTURA_GESTION`, helpers KPIs/resumen/`serie_kpis_mensual`.  
**Ventas brutas en KPIs:** suma cuentas 4xx (misma base que tendencia).  
**Presentación:** `|dinero`; % con 1 decimal.

---

## 8. Costeo

- Blueprint `costeo`: mapeo, costos directos, reglas, GAV, simuladores, rentabilidad. Entrada: `/costeo/mapeo` (menú Gestión → Contab → Costeo de Productos).
- Periodo **predeterminado**: mes más reciente con movimiento en el mayor. El filtro de mes se puede cambiar a cualquiera.
- Ventas: misma capa NETO/presentación que dashboard (`obtener_datos("comercial")`); agrupación con clave única `EMPANADA DE QUESO CRUDA`.
- Si Drive no entrega `mayor.xlsx` o el mes aún no tiene movimientos, las pantallas quedan vacías (no 500). El simulador inicializa costos automáticos de pizza/empanada en 0 cuando no hay mayor del periodo.
- Archivos: `routes/costeo_routes.py`, `utils/costeo_manager.py`, templates `templates/contab/costeo_*.html`.

---

## 9. Finanzas

- Flujo de caja, banco, pagos, respaldos (`routes/finanzas_routes.py`, `templates/finanzas/*`).
- Archivos de respaldo bajo uploads/finanzas según rutas del blueprint.

---

## 10. Sucursales

- Pizarra operativa, historial, tareas, comprobantes, anuncios (`routes/sucursales_routes.py`).
- Anuncios HTML desde config; API anuncio activo para pizarra.

---

## 11. Configuración

- Usuarios, roles/accesos, categorías, productos, anuncios, cargas, **notificaciones**.
- **Notificaciones:** `/config/notificaciones` (permiso `config.notificaciones`). Destinatarios + envío automático (días/hora Chile) en `data/notificaciones_config.json` (por ahora solo `buk_alertas`). Cron: `GET|POST /config/notificaciones/cron` con `MAIL_SYNC_TOKEN` — **preferir 1×/día** a la hora configurada (no cada 15 min; ver resumen operativo §12). Envío vía `utils/mail_smtp.py` (`SMTP_*` o fallback `IMAP_*` de Arqueo).
- **Import comercial:** `/config/comercial` (últimas 15 + upload); historial `/config/comercial/cargas`; revertir `POST …/revertir/<carga_id>` (CASCADE a `ventas_comercial`).
- **Sucursal de cada archivo:** se elige en pantalla de la lista oficial `SUCURSALES_COMERCIAL` (`utils/ventas_excel_import.py`), precargada por `sugerir_sucursal_comercial` (formato «Sem. NN Sucursal» o alias dentro del nombre; `POST /config/comercial/sugerir-sucursal`). Sin sucursal válida el archivo no se carga. Cada archivo se guarda completo o nada (commit por archivo).
- **Corregir sucursal de una carga:** columna Sucursal en ambas tablas de cargas → `POST /config/comercial/sucursal/<carga_id>` (solo valores oficiales; actualiza todas sus líneas e invalida caché). Nombres fuera de la lista se marcan «(revisar)»; `SUCURSALES_COMERCIAL_HISTORICAS` (Nunoa) se respetan sin marca.
- **Revisar días faltantes:** botón en `/config/comercial` → `GET /config/comercial/dias-faltantes?dias=N` (7–400; default 90). Por sucursal oficial lista los días sin ninguna venta (rangos con día de la semana) entre el inicio del periodo —o su primera venta si es nueva— y su última venta; aparte, el «atraso» hasta el último día cargado de cualquier sucursal. Feriados/cierres aparecen como faltantes (se distinguen por la fecha). Lógica: `utils/ventas_dias_faltantes.py` (usa `idx_vc_fecha`; bajo demanda).
- **Boletas repetidas (aviso):** al subir, `utils/ventas_duplicados.boletas_repetidas` busca las boletas del archivo en otras cargas de las mismas fechas (índice `idx_vc_fecha`). El reporte trae `repetidas`; la pantalla avisa y ofrece `POST /config/comercial/quitar-repetidas/<carga_id>` (borra de esa carga las boletas que ya estaban en otra y rearma su resumen). Caso típico: dos archivos semanales con el mismo día de borde.
- **Sucursal nueva:** agregarla a `SUCURSALES_COMERCIAL` y, si los archivos la escriben distinto, a `SUCURSAL_ALIAS`. JS: `static/js/comercial_sucursal.js`; celda: `templates/config/_comercial_sucursal.html`.
- Carga agrícola y utilidades asociadas en el mismo blueprint (`routes/config_routes.py`).
- Tras import: invalidar caché (`forzar_actualizacion`) / `/refresh` con sesión.

---

## 12. Arqueo de caja

**Permiso:** `arqueo_caja`. **Base:** `/arqueo-caja`.

**Objetivo:** import Excel sistema, captura terreno por día/caja/canal, cuadratura, auditoría, export, reporte tipos de pago, bandeja PDF correo.

### Datos

| Tabla | Rol |
|--------|-----|
| `arqueo_caja_cargas` | Cabecera carga |
| `arqueo_caja_lineas` | Líneas import; base de canales (`desc_cta`) |
| `arqueo_caja_terreno` | UK sucursal+fecha+canal_norm+caja; monto, propina, notas |
| `mail_pdf_inbox` | Metadata PDFs IMAP |

JSON UI (sin tabla): `instance/arqueo_canales_ui.json`, `instance/arqueo_tipos_pago.json`.

### Rutas clave

| Ruta | Uso |
|------|-----|
| `…/import`, `…/revertir/<id>` | Carga / borrado sistema |
| `…/terreno` (+ bundle eliminar/notas) | Captura grilla |
| `…/canales-ui`, `…/tipos-pago` | Admin etiquetas / agrupación |
| `…/cuadratura` | Día o `?vista=semana` |
| `…/cuadratura/auditoria`, `…/export.xlsx` | Detalle / Excel |
| `…/reporte-tipos-pago` | % tipos y sucursales; corrección canal terreno |
| `…/correo-pdf*` | Bandeja IMAP; sync sesión o cron `MAIL_SYNC_TOKEN` |

**Portada (`/arqueo-caja/`):** grilla sucursal × últimos 7 días (`?hasta=` para navegar) con estado: conciliado, diferencia, falta terreno, falta sistema; chips S (sistema importado), C1, C2. Clic → import, terreno (caja faltante) o cuadratura del día. 2 consultas agrupadas (`_datos_rango`).

**Import:** si el archivo trae fechas que ya tienen líneas en esa sucursal, el archivo queda en `uploads/arqueo_pendiente/` (token en sesión, se borra a las 24 h) y se pide: *Reemplazar* (borra líneas de esa sucursal en esas fechas, recalcula `registros_insertados` y quita cargas que quedan vacías), *Agregar de todas formas* o *Cancelar*. La captura terreno no se toca.

**Captura terreno:** grilla por caja con Esperado (sistema del día, ambas cajas), monto ya guardado en la otra caja, monto, propina y diferencia en vivo (C1+C2 − sistema). Botones Guardar / Guardar y pasar a Caja 2 / Guardar y ver cuadratura. Aviso al salir con cambios sin guardar. Interruptor "ocultar canales sin movimiento" (preferencia en `localStorage`). Montos: coma = decimal; "15.000" o "1.234.567" (grupos de 3 tras el punto, sin coma) = miles (`parse_monto_entrada`).

**Sucursal recordada:** `session["arqueo_sucursal_id"]` (terreno, cuadratura, import). En terreno se usa solo si la URL no trae `sucursal_id` ("Todas" envía vacío). Cuadratura sin parámetros precarga sucursal + ayer pero no consulta hasta *Ver* (regla de filtros).

**Cuadratura:** terreno = Caja1+Caja2 por canal; sistema = total sucursal/día. Conciliado si diff 0 y hay datos. Flechas día/semana y accesos a editar cada caja.  
**Rendimiento:** 1 conexión MySQL por petición (`utils/arqueo_db.py`, también usada por `arqueo_reporte_tipos`); JSON de canales/tipos de pago cacheados por mtime; catálogo de canales (`_distinct_norms_globales`) en memoria con versión = conteo/máx/suma de `arqueo_caja_cargas` + TTL 10 min (invalidado al importar/revertir).  
**Cron sync PDF:** `POST …/correo-pdf/sync-token` + header `X-Mail-Sync-Token`.  
La casilla `IMAP_*` también alimenta el envío SMTP compartido si no hay `SMTP_*` (ver Config → Notificaciones / `utils/mail_smtp.py`).  
**Archivos:** `routes/arqueo_caja_routes.py`, `utils/arqueo_caja_*`, `utils/arqueo_db.py`, `utils/mail_imap_inbox.py`, `utils/correo_pdf_service.py`, `templates/arqueo_caja/*`.

---

## 13. DespachoWeb

**Permiso:** `despacho_web` (roles tipicos: superusuario, admin, logistica). **Base:** `/despacho-web`.

**Objetivo:** traer los pedidos de la tienda web (importación directa desde WooCommerce o facturas PDF), persistir órdenes MySQL. El equipo de despacho actualiza estados desde **Entregas (celular)** (abajo); AppSheet queda opcional.

### Datos

| Tabla | Rol |
|--------|-----|
| `Productos` | Catálogo; alta automática desde PDF |
| `Orden` | Cabecera (`n_orden` PK, estados, comuna, etc.) |
| `` `Detalle O.C` `` | Líneas |

### Flujos

| Modo | Entrada | Flujo |
|------|---------|--------|
| **Tienda web (recomendado)** | Botón «Importar pedidos web» + fecha desde | Lee pedidos pagados por la API WooCommerce y guarda los que falten (ver abajo) |
| Unitario | 1–5 PDFs | Validación split-screen |
| Masivo | 1 PDF multipágina (máx. 100) | Resumen lote → validar una a una |
| Ruta Maps | Pedidos Pendiente/Armado/En Ruta | Optimizar (OpenRouteService) → abrir Google Maps |

Estados: Pendiente, Retiro Costanera, Armado, En Ruta, Entregada, Anulado.  
Celular normalizado `+569…`. Impresión operacional: `…/ordenes/<n>/imprimir` (no DTE SII).  
Dependencias: `pdfplumber`, `pypdf`, `requests` (ORS).  
**Archivos:** `routes/despacho_web_routes.py`, `utils/despacho_web_*.py`, `templates/despacho_web/*`, `static/js/despacho_web_validar.js`, `static/js/despacho_web_ruta.js`.

### Estado «Sin contacto»

Para pedidos que se intentaron entregar y el cliente no está, no responde o no retira. **No es anulación**: el pedido sigue vigente.
- Sale de la bandeja de Pendientes, de Armar ruta y de la lista del repartidor (no cuenta como pendiente).
- En `/despacho-web` aparece «· N sin contacto» junto a la bandeja, con enlace a Administrar órdenes filtrado.
- Se marca desde la edición de la orden (oficina) o desde el celular: «No se entregó…» + casilla «pasar a Sin contacto» (exige escribir qué pasó; queda en el historial).
- Si el cliente aparece, se devuelve a Pendiente desde la edición de la orden.

### Importar desde la tienda web (WooCommerce)

**Acción:** `POST /despacho-web/importar-tienda` (campo `desde`, máx. 120 días atrás; por defecto últimos 7 días). Bajo demanda, sin cron.

- Lee `GET /wp-json/wc/v3/orders` de huentelauquen.cl con estados `completed` y `processing` (pagados). Cancelados/fallidos no se traen.
- Salta los `n_orden` que ya existen: se puede pulsar varias veces sin duplicar.
- Mapeo: `n_orden` = n.º de pedido; cliente = nombre de envío (si la compra la hizo otra persona va en `obs` como «Compra: …»); comuna = código `CL_xxx` de la «Región» de la tienda traducido con `/data/countries/cl` (respaldo fijo en `utils/despacho_web_woo.py`); dirección = `address_1, comuna`; `address_2` y nota del cliente a `obs`; celular = teléfono de facturación.
- Líneas con **IVA incluido** (`total + total_tax`, igual que la factura PDF) y línea «Envío» si el despacho tiene costo.
- Estado inicial «Retiro Costanera» si el método es retiro (`local_pickup`), si no «Pendiente». `creado_por` = `<usuario> (tienda web)`; `respaldo` vacío (no se guarda PDF).
- Pedidos con celular inválido u otro problema se listan en pantalla para cargarlos con PDF o corregirlos.
- **Imprimir (🖨):** `…/ordenes/<n>/imprimir` muestra la **factura PDF original de la tienda** (plugin PDF Invoices & Packing Slips): pide el `order_key` por API y abre `admin-ajax.php?action=generate_wpo_wcpdf&document_type=invoice&access_key=<order_key>`; se entrega en línea y no se guarda. Si la tienda no responde, cae al comprobante armado desde la base (`?interno=1` lo fuerza).
- **Imprimir las nuevas:** tras importar, botón que abre `GET /despacho-web/imprimir-lote?n=a,b,c` — une en memoria (pypdf) las facturas de hasta 25 pedidos en un solo PDF (la tienda tarda ~8 s por factura; se piden de a 4 en paralelo).
- Requisito en la tienda: PDF Invoices → Avanzados → «Tipo de acceso al enlace del documento» = **Completo** (activado 2026-12-01).

**Variables:** `WOO_URL` (default `https://huentelauquen.cl`), `WOO_CONSUMER_KEY`, `WOO_CONSUMER_SECRET` — clave REST API con permiso **Lectura** (WooCommerce → Ajustes → Avanzado → REST API). En producción van en Application Environment de cPanel.  
**Archivo:** `utils/despacho_web_woo.py`.

### Armar ruta (Maps + ORS)

**Pantalla:** `GET /despacho-web/ruta` — botón «Armar ruta» en el índice DespachoWeb.

1. Filtrar órdenes con dirección en estados Pendiente / Armado / En Ruta (excluye Anulado, Entregada, Retiro Costanera).
2. Seleccionar pedidos y reordenar manualmente (drag-and-drop) si hace falta.
3. **Optimizar (ORS):** geocodifica origen + paradas y reordena con VROOM (`POST …/ruta/optimizar`). Requiere `ORS_API_KEY`.
4. **Abrir Google Maps:** genera enlaces directions con el orden actual, sin API Google (`POST …/ruta/enlaces`). Máx. 10 paradas por enlace; rutas largas se parten en «Ruta 1», «Ruta 2», etc.
5. **Puntos sin ruta:** `POST …/ruta/puntos-google` — genera KML temporal y abre **todos los pins juntos** en Google Maps (una ventana, sin trazar camino). `GET …/ruta/kml/<token>.kml` sirve el archivo (público, token aleatorio). **Mapa solo puntos** (`POST …/ruta/puntos-mapa`) — mapa embebido Leaflet/OSM (requiere ORS).
6. Enlace 📍 por fila: `GET …/ruta/maps/<n_orden>` → búsqueda Google de esa dirección.

**Variables `.env`:** `ORS_API_KEY` (cuenta gratuita en openrouteservice.org), `ORS_ORIGEN_DESPACHO` (punto de salida; editable en la UI). Sin clave ORS: orden manual + enlaces Maps siguen funcionando.

**Limitaciones:** Google Maps URL no reoptimiza; solo navega el orden entregado. Geocoding OSM puede fallar con direcciones vagas. Cuota free ORS ~500 optimizaciones/día.

### Entregas (celular)

**Para qué:** que el equipo de despacho cambie estados y registre entregas desde el celular, sin AppSheet. **Base:** `/entregas` (`entregas_bp`). **Permiso:** `despacho_web.entregas` (hijo de `despacho_web`: admin/logística también entran). **Rol de repartidor:** `despacho` — solo ve esta sección; página de inicio `entregas.lista`; sesión 12 h.

| Pantalla | Ruta | Qué hace |
|----------|------|----------|
| Mis entregas | `GET /entregas/?tab=pend\|ok\|todas&q=` | Contadores (pendientes, armadas, en ruta, entregadas hoy), buscador, pestañas. *Por entregar* = Pendiente/Armado/En Ruta/Retiro Costanera (orden: en ruta → armadas → pendientes → retiro, luego comuna). Botón WhatsApp con mensaje precargado según estado: Pendiente → «Hola {cliente}, lo contactamos de Huentelauquen por su pedido {N°}, su despacho va en camino.»; Retiro Costanera → «…, el cual se encuentra disponible para retiro.» + línea «Para retiro en Costanera Center 5to Piso, desde las 10:00 a las 21:00 hrs todos los dias.»; otros estados abren el chat vacío. *Entregadas* = últimos 7 días. *Todas* = activas + cualquier cambio de los últimos 30 días. Botón principal por tarjeta según estado: Marcar armada → Salir a ruta → Entregar. |
| Salir a ruta | `POST /entregas/salir-a-ruta` | Todas las `Armado` pasan a `En Ruta`. |
| Detalle | `GET /entregas/<n>?abrir=entregar\|fotos` | Dirección, Cómo llegar / Llamar / WhatsApp, productos, obs., fotos, movimientos. Hojas: confirmar entrega (fotos + obs.), agregar fotos, cambiar estado (corregir errores), «No se entregó» (nota sin cambiar estado). |
| Cambiar estado | `POST /entregas/<n>/estado` | `estado` ∈ Pendiente/Armado/En Ruta/Entregada (+ `obs`, `fotos[]`). Actualiza `Orden.estado`, `fecha_estado` y el estado de todas las líneas de `Detalle O.C`. Anulado no se toca desde aquí. |
| Fotos | `POST /entregas/<n>/fotos`, `GET /entregas/<n>/foto/<id>` | Hasta 6 por envío; el navegador las achica a 1600 px JPEG antes de subir. Se sirven solo con permiso. |
| Listo | `GET /entregas/<n>/listo` | Confirmación, quién y cuándo, agregar foto, aviso WhatsApp al cliente (mismo texto que la columna «Mensaje Whatsapp» de AppSheet). |

**Datos:** `despacho_entrega_log` (se crea sola, y agrega sola las columnas nuevas): `accion` = estado / foto / nota, estado anterior y nuevo, `foto_ruta`, `obs`, `usuario`, `creado_at`, y para fotos `drive_estado` (pendiente / subiendo / ok / error), `drive_url`, `drive_error`, `drive_intentos`, `drive_intento_at`, `local_borrado`. **No** usa `Orden.respaldo` (ahí está el PDF de la factura).

**Fotos — servidor + Drive (`utils/despacho_entregas_drive.py`):**
- Se guardan primero en `uploads/despacho_web/entregas/<n_orden>/` (el repartidor no espera a Drive).
- Las sube a **Drive `contabilidad/despachos/`** una petición aparte que el navegador lanza al mostrar la página (`POST /entregas/sincronizar-drive`, hasta 5 por vez; también al abrir la lista o una orden con fotos pendientes). No se usan hilos: en Passenger la conexión saliente desde un hilo tras la respuesta se cortaba (`RemoteDisconnected`). Sube vía Apps Script (§ 19, `accion: imagen`, `carpeta: despachos`; nombre `<n_orden>_<fecha-hora>-<id>.jpg`; **sin enlace público**).
- Antes de subir hace `accion: ping`: si el script publicado no responde `OK:despachos` (versión anterior), no sube nada y las fotos quedan pendientes.
- Si falla, reintenta al abrir Entregas con espera creciente (2, 4, 8… min, máx. 6 h; hasta 15 intentos).
- **Limpieza:** una vez por hora, borra del servidor las fotos con más de 60 días **ya confirmadas en Drive** (`local_borrado = 1`); se abren con el enlace de Drive. Nunca borra una foto que no esté en Drive.
- Variables: `ENTREGAS_DRIVE=0` (desactiva Drive), `ENTREGAS_DRIVE_WEBHOOK`, `FOTOS_DIAS_SERVIDOR` (default 60).

**Archivos:** `routes/despacho_entregas_routes.py`, `utils/despacho_entregas.py`, `utils/despacho_entregas_drive.py`, `utils/sesion_roles.py`, `templates/entregas/*`, `static/css/entregas.css`, `static/js/entregas.js`.

**Alta de un repartidor:** Config → Usuarios: crear usuario con rol `despacho`. Centro de Accesos: rol `despacho` → sección «Entregas (celular)» y página de inicio «Entregas (celular)» (si el rol no aparece en `data/roles_config.json`).

---

## 14. Fábrica (empanadas)

**Permiso:** `fabrica`. Rutas en `routes/fabrica_routes.py`.

- Calendario: `/fabrica/calendario` — grilla + **resumen mensual** (kg/g `|metrico`, merma/%, g/empanada, unidades).
- Tabla `fabrica_produccion` (fecha, cant_producida, quesos, rendimiento, stocks, etc.).
- Modal detalle: neto empanada = inicial − pizza − merma; promedios con `HuenteFmt.metrico`.
- Admin datos: `templates/fabrica/admin_datos.html` (según desplegado).

**Pendiente de negocio (no implementado aún):** campos explícitos “Empanada” vs `cant_producida` y “Queso cortado para empanada” — definir con operaciones antes de ALTER (ver bitácora).

---

## 15. Fábrica Papaya

**Permiso:** `fabrica_papaya`. Captura principal **AppSheet** → MySQL; web consulta/corrige (supervisor+).

### Tablas

`papaya_conceptos`, `papaya_cierre_stock` (inicial/ajuste), `papaya_dia_mp`, `papaya_dia_elaboracion`, `papaya_dia_transformacion`, `papaya_despacho_guia`, `papaya_dia_despacho`, `papaya_semana_stock_real`.

DDL: `QUERY_FABRICA_PAPAYA_PRODUCCION.sql` + migraciones en `QUERY_CAMBIOS_PRODUCCION.sql`.  
Datos: `DATA_FABRICA_PAPAYA_IMPORT.sql` / `scripts/export_fabrica_papaya_sql.py` / import Excel `scripts/import_fabrica_papaya_excel.py`.

### AppSheet guías

1. Cabecera `papaya_despacho_guia` → 2. líneas `papaya_dia_despacho` con `guia_id` → stock por línea. Histórico Excel puede tener `guia_id` NULL.

### Reglas

- Semana lun–dom ISO (Chile).
- Stock MP, intermedios, rendimiento pelador (días con elaboración y kg útiles &gt; 0).
- Propuesta stock domingo; cierres inicial/ajuste pisan calculado.

### Rutas web

`/fabrica-papaya/semana`, `/mes`, `/dia/<fecha>`, POST correcciones mp/elaboracion/transformacion/despacho, `/stock-real`, `/conceptos`, `/cierre-stock`.

**Archivos:** `routes/fabrica_papaya_routes.py`, `utils/fabrica_papaya_*.py`, `templates/fabrica_papaya/*`.

---

## 16. Buk (RRHH + Asistencia)

**Solo lectura / documentos hacia Buk** (no persiste nómina en Huente salvo JSON locales de UI). Permiso menú Buk.

| Pieza | Rol |
|--------|-----|
| `utils/buk_api.py` | RRHH: empleados, áreas, recintos |
| `utils/buk_asistencia_api.py` | Marcajes, turnos, recintos Ctrlit |
| `utils/buk_presencia.py` | Cruce nómina + marcaje día |
| `utils/buk_calendario.py` | Mes: turnos + marcajes, horas netas |
| `utils/buk_alertas.py` + `buk_alertas_revisadas.py` | Alertas + checkbox revisada (`data/buk_alertas_revisadas.json`) |
| `utils/buk_alertas_correo.py` | Arma y envía resumen de alertas (destinos en Notificaciones) |
| `utils/buk_colacion_config.py` | Colación por recinto JSON |
| `utils/buk_ausencias.py` | Días sin marca en el mes |
| Encuestas | PDF + subida docs (`buk_encuesta_pdf`, `buk_documentos`, `buk_notificacion`) |
| Correo salida | `utils/mail_smtp.py` + `smtp_settings()` (SMTP_* o IMAP_*); From visible `SMTP_FROM_NAME` (default Huentelauquen) |
| Plantilla reportes | `utils/mail_reporte_html.py` — HTML con tablas/colores reutilizable por módulo |

**Rutas:** `/buk`, `/buk/asistencia`, `/buk/ausencias`, `/buk/calendario`, `/buk/alertas`, `POST /buk/alertas/enviar`, `/buk/encuestas`, APIs JSON. Overlay: `static/js/buk_loading.js`.

**Env:** `BUK_TENANT`, `BUK_AUTH_TOKEN` (RRHH); `BUK_ASISTENCIA_TOKEN` (**distinto**); opcional `BUK_ASISTENCIA_API_BASE`, `BUK_ENCUESTA_CARPETA`, flags notificación / `SMTP_*` (o casilla `IMAP_*`).

**Reglas:** consultas por id/código/RUT; horas UTC → `America/Santiago`. Horas netas = (salida − entrada) − colación (prioridad: turno Buk → grupo día → default sucursal). Alertas con corte **ayer**; sin turno mes = 0 jornadas laborales (`HH:MM-HH:MM`) en el mes. Envío de alertas: solo no revisadas; destinarios en Config → Notificaciones.

**Turnos / descanso / rotación:** Buk marca días sin jornada con `horarioTurno: "-"` (Descanso, Turno Base en otro recinto). Solo horario válido genera «Sin marca» si falta entrada. Al filtrar recinto A: jornada en B → celda **↗ sucursal**; banner evaluación (días turno aquí, descansos, días en otras sucursales).

---

## 17. Reglas NETO y presentación comercial

*(Compartidas por dashboard, costeo, horario, histórico, etc. Código: `utils/sheet_cache.py`.)*

**NETO comercial**

- Bruto línea con IVA (default): `CANTIDAD × PRECIO_LIS`.
- Excepción docena POS (`DOCENA EMPANADA CRUDA`…): `CANTIDAD × PRECIO` (si PRECIO 0 → LISTA).
- QUESO PIEZA (KG): lista × cant; lista 0 → PRECIO.
- DESPACHO WEB: neto sin `/1.19` cuando aplica.
- Familia Promoción: **excluida** del dataframe KPI (salvo módulo Promos).

**Notas de crédito:** se importan si vienen negativas (restan).

**Presentación (solo memoria; BD intacta)**

- Unificación producto a `EMPANADA DE QUESO CRUDA` cuando aplica máscara.
- Familias/rubros normalizados (Otros, Quesos, Empanadas, Papaya, etc.); empanada queso frita → familia Empanadas.

---

## 18. Cachés y `/refresh`

| Capa | Dónde | Invalidación |
|------|--------|----------------|
| Servidor | `_cache` en `sheet_cache.obtener_datos` | `forzar_actualizacion` / import / reinicio WSGI |
| Navegador | JS dashboard / histórico | Recarga página o cambio de query |
| Manual | `GET /refresh` | Requiere **sesión**; `refrescar_todo_el_cache` |

Si “no veo la última carga”: import + invalidación + `/refresh` logueado antes de depurar lógica.

### Resumen de ventas comerciales (2026-11-29)

`obtener_datos("comercial")` ya no lee las ~800 mil líneas cobradas: lee **`ventas_comercial_resumen`** (neto y cantidad por día, sucursal, familia y producto; ~70 mil filas). Columnas del DataFrame: `FECHA, DESCRIPCION, FAMILIA, CANTIDAD, SUCURSAL, NETO, SEMANA, AÑO` (sin `N_BOLETA`, `PRECIO`, etc.).

| Tabla | Grano | Uso |
|-------|-------|-----|
| `ventas_comercial_resumen` | carga × día × sucursal × familia × producto | Dashboard, Ventas, Costeo, Histórico |
| `ventas_comercial_boletas_dia` | carga × día × sucursal (`es_total=1`) y × familia (`es_total=0`) | Ticket promedio (`obtener_boletas_comercial`) |
| `ventas_comercial_resumen_carga` | carga | Qué cargas tienen resumen y con qué `RESUMEN_VERSION` |

- Se calcula con `procesar_neto_comercial_mismo_que_dashboard` (mismas reglas), carga por carga: `utils/ventas_resumen.py`.
- Se arma al subir cada archivo; se borra al revertir; se actualiza al cambiar la sucursal de una carga.
- **Respaldo automático:** si alguna carga no tiene resumen en la versión vigente, la caché vuelve a leer las líneas (`lineas_comercial_df`, mismo resultado, más lento).
- **Si cambian las reglas de NETO/presentación:** subir `RESUMEN_VERSION` y luego Configuración → Ventas Comercial → Resumen de ventas → **Reconstruir todo**.
- **Si se corrigen ventas directo en la base (phpMyAdmin):** el resumen no se entera → **Reconstruir todo** (o la carga afectada).
- Excel «Detalle» de Ventas sigue saliendo línea por línea (lee las líneas del periodo pedido).
- Pantallas que leen líneas con su propio SQL (no usan el resumen): Ventas por horario, Promos, Reportería PDF, export diagnóstico del dashboard.
- Tablas: se crean solas (`CREATE TABLE IF NOT EXISTS`, una vez por proceso); DDL también en `QUERY_CAMBIOS_PRODUCCION.sql`.

---

## 19. Drive vía Apps Script (archivos / fotos)

**Descubrimiento operativo (2026-08-10):** para guardar desde la web documentos pesados, imágenes o fotos (cámara) en Google Drive, **no** usar la service account (`credenciales_google.json` / `drive_utils`) contra una carpeta de *Mi unidad*: suele fallar por **cuota 0 GB** de la SA. El camino que sí funciona es el mismo que el mayor: **Flask → POST → Apps Script Web App → DriveApp** (escribe con la cuenta dueña del script, que sí tiene cuota).

### Piezas en uso

| Pieza | Valor / archivo |
|--------|------------------|
| Proyecto Apps Script | `SubirArchivosRender` |
| Web App URL | `https://script.google.com/macros/s/AKfycbxUK2SQ_fDaX1wEcTDLfnefcZPCZDp3A5rrqd2gZ6KBHV7qbBuysYTXltBBLXraNGj7/exec` |
| Carpeta padre Drive | `contabilidad` ID `1zFjARS82JAuay19WxxgepBl7jYylgPIn` |
| Subcarpeta respaldos | `respaldoimagenes` (varios archivos; no borra el mayor) |
| Subcarpeta entregas | `despachos` (`carpeta: "despachos"`; se crea sola; privada) — fotos de Entregas |
| Código canónico del script | [`docs/apps_script_SubirArchivosRender.gs`](apps_script_SubirArchivosRender.gs) |
| Contab (mayor) | [`routes/contab_routes.py`](../routes/contab_routes.py) → `enviar_archivo_a_script` |
| Prueba UI | `/drive-prueba/` — [`routes/drive_prueba_routes.py`](../routes/drive_prueba_routes.py) |

### Contrato JSON (obligatorio)

Enviar body como **texto JSON** con `Content-Type: text/plain; charset=utf-8` (evita que se confunda con form-urlencoded y caiga al camino del mayor).

**Agregar archivo/imagen/foto** (no toca `mayor.xlsx`):

```json
{"accion":"imagen","nombre":"foto.jpg","mime":"image/jpeg","base64":"..."}
```

Respuesta OK: `OK:https://drive.google.com/file/d/...`  
Cada llamada **crea un archivo nuevo** en `respaldoimagenes` (se pueden acumular muchos).

**Reemplazar libro mayor** (único camino que manda a papelera el `mayor.xlsx` anterior):

```json
{"accion":"mayor","base64":"..."}
```

Respuesta OK: `OK`

**Reglas de seguridad del script**

- Solo `accion === "mayor"` llama a `reemplazarMayor` (papelera + crear).
- `accion === "imagen"` solo `createFile` en la subcarpeta.
- Tras editar el `.gs`: **Implementar → Nueva versión** (guardar no actualiza el `/exec`).
- No probar `doPost` con el botón Ejecutar del editor (`postData` no existe).

### Cómo reutilizarlo en un módulo futuro

1. En Flask: leer bytes del upload o de la cámara → `base64` → `requests.post(URL, data=json.dumps({...}).encode("utf-8"), headers={"Content-Type": "text/plain; charset=utf-8"}, timeout=90)`.
2. Guardar en BD solo metadatos ligeros (id Drive, URL, nombre, módulo, usuario, fecha) — **no** el binario en MySQL.
3. Si hace falta otra carpeta: ampliar el script (`accion` + nombre de carpeta) o crear subcarpeta hija y apuntar ahí; no mezclar con el camino `mayor`.
4. Referencia de prueba: menú Utilidades → Prueba Drive (`permiso` `utilidades`).

### Límites y frecuencia (Apps Script / práctica Huente)

Límites oficiales de Google pueden cambiar; ver [cuotas Apps Script](https://developers.google.com/apps-script/guides/services/quotas). En la práctica para este patrón:

| Límite | Valor orientativo | Nota |
|--------|-------------------|------|
| Runtime por request | **6 min** | Suficiente para un archivo; no para lotes enormes en un solo POST |
| Ejecuciones simultáneas | **~30 / usuario** (dueño del script si “Execute as me”) | Muchos usuarios subiendo a la vez pueden fallar; reintentar |
| Tamaño POST / URL Fetch | hasta **~50 MB** teórico | Base64 infla ~33%; en Huente la web corta a **8 MB** del archivo original (`drive_prueba`) |
| Cuota Drive | Cuenta Google dueña del script | No la service account |
| Web App | No recibe bien `multipart/form-data` | Siempre JSON + base64 en el body |
| Frecuencia diaria | No hay “N fotos/día” fijo documentado para Web Apps | El cuello real suele ser runtime, simultaneidad y tamaño; uso interno moderado (decenas/cientos al día) suele ir bien |

**Recomendaciones de producto**

- Fotos: comprimir/redimensionar en el cliente (p. ej. JPEG ≤ 1–2 MB) antes del POST.
- Un archivo por request; no empaquetar ZIP gigantes en un solo `doPost`.
- Si el volumen crece mucho (miles/día o archivos muy grandes): valorar Shared Drive + API, o almacenamiento en el servidor/hosting.
- Service account: útil para **leer** Drive (mayor); no confiar en ella para **escribir** en Mi unidad.

### Relación con Contabilidad

Contab Archivos sigue siendo el dueño del mayor; el camino `imagen` es independiente y no debe usarse para pisar el Excel. Detalle Contab: §7.

---

## 20. Fondos por Rendir (FxR)

**Objetivo:** capturar comprobantes (foto/PDF) en el hosting, completar datos (prioriza PC), marcar **Preparada**, revisión por **superusuario** en pantalla completa, **Aprobar** → un PDF a Drive y borrar staging. Sin OCR.

**Permiso:** `fxr` (menú «Fondos por Rendir»). Catálogos y aprobación: rol `superusuario`.

**Visibilidad:** cada usuario ve solo su inbox y sus rendiciones. El superusuario ve la cola de **preparadas**, puede abrir cualquier rendición, y tiene listado de **todas las aprobadas** (`/fxr/aprobadas` + resumen en home) con enlace al PDF en Drive.

**Perfil usuario (Config → Usuarios):** `nombre` (aparece en la rendición en vez del email) y `fxr_centro_costo_id` (CC por defecto en líneas nuevas + área sugerida). En la rendición: `comentario_firma` bajo el total (ej. «Depositar en cuenta…»).

**Rutas:** `/fxr/` — [`routes/fxr_routes.py`](../routes/fxr_routes.py). Utils: `utils/fxr_db.py`, `fxr_files.py`, `fxr_pdf.py`, `fxr_drive.py`. Templates: `templates/fxr/*`. JS: `static/js/fxr_pulir.js`. Staging: `uploads/fxr/` (gitignored).

**Flujo captura:** móvil → **Fotografiar** guarda solo en inbox; completar/pulir en PC. Inbox → seleccionar → **Rendir seleccionados** crea borrador y abre **`/fxr/rendicion/<id>/completar`** (fullscreen: comprobante | formulario). Dueño en `preparada` puede **Retirar y corregir** (vuelve a borrador). Revisor (super) en revisión: **editar datos**, **quitar comprobante → inbox** (motivo + correo), y en imágenes **recortar por arrastre / girar in-place** (auto-guarda, `POST …/revision-imagen`). **Pulir** (`/fxr/…/pulir`): jscanify + selección por **arrastre rectangular** + «Reset selección» + esquinas finas. **Agregar del inbox** en rendición editable.

**Edición línea:** split imagen | formulario con fondos **opacos** (sin overlay transparente).

**Revisión:** `/fxr/revision/<id>` pantalla completa; un comprobante grande a la vez; flechas / teclado ←→; panel lateral opaco con datos y chips de navegación.

**Vista previa:** hoja blanca aislada del tema oscuro; encabezados amarillos con texto negro; concepto con wrap.

**Tablas / estados / PDF:** sin cambio de modelo; correlativo al aprobar; PDF Carta a Drive vía Apps Script (`accion=imagen`).

---

## 21. Reportería

**Objetivo:** guardar reportes de ventas con nombre y filtros, generar un PDF en neto (pantalla bloqueada) y enviarlo a mano por correo. Sin cola ni cron.

**Permiso:** `reporteria` (menú «Reportería»). En roles nuevos, `admin` y `gerencia` lo traen en el default de [`utils/roles_config.py`](../utils/roles_config.py). Un `data/roles_config.json` ya existente no se actualiza solo: hay que marcar el permiso en Config → Accesos (superusuario con `*` ya entra).

**Rutas:** `/reporteria/` listado; `/reporteria/nuevo` y `/reporteria/<id>/editar`; `POST /reporteria/guardar`; `POST /reporteria/<id>/generar`; `GET /reporteria/<id>/pdf`; `POST /reporteria/<id>/enviar`; `POST /reporteria/<id>/eliminar`.

**Tipo `ventas` (Reporte Ventas).** Es el primer bloque. El nombre del reporte se puede cambiar; el tipo queda fijo en `ventas` para, más adelante, juntar varios reportes en un solo PDF con numeración continua. Todavía no existe el compositor ni otros tipos (evolución de precios, histórico, horarios).

**Variables del formulario:** empresa (`comercial` o `agricola`), periodicidad (`semanal` o `mensual`) y un periodo base opcional (semana 1–53 o mes 1–12, más el año). Vacío = última venta cobrada del sistema. Ese periodo cierra la ventana de 6 (seis semanas ISO o seis meses) y es el de las secciones 1, 2 y 4. El PDF incluye todas las sucursales y todas las familias. Si cambia empresa, periodicidad o periodo, el PDF anterior se invalida.

**Neto:** misma regla que el dashboard. Comercial reutiliza `procesar_neto_comercial_mismo_que_dashboard` (promoción fuera). Agrícola: `SUB_RENGL / 1.19`; la «sucursal» es el canal (`BOLETAS`, `FACTURA`, `TRABAJADOR`) según `des_client`. La consulta filtra por fecha (rango actual y rango del año anterior), no usa `obtener_datos()`.

**PDF (apaisado), en este orden:**

1. Periodo base: neto consolidado, ticket promedio (neto / comprobantes), torta por sucursal y torta por familia con el monto en la leyenda, y fichas de las 4 familias de mayor neto (cantidad, neto, $/Und).
2. Tabla breve de sucursales de ese periodo contra el mismo corte del año anterior.
3. Hoja siguiente: solo el consolidado de los 6 periodos (línea roja del año actual con área, línea gris punteada del año anterior). Otra hoja: sucursales de a dos.
4. Todos los productos del periodo base, agrupados por familia (Empanadas, Papayas, etc.). Bajo cada sucursal, las columnas son el año y el anterior.

El archivo queda en `uploads/reporteria/reporte_<id>.pdf`. El periodo en curso se marca incompleto. Eliminar borra la fila y el PDF.

**Correo:** icono del listado, solo si el estado es `listo`. Si no hay correos guardados, los pide y los guarda. Adjunto PDF vía `enviar_correo(..., adjuntos=)`.

**Archivos:** `routes/reporteria_routes.py`, `utils/reporteria_db.py`, `utils/reporteria_ventas.py`, `utils/reporteria_pdf.py`, `templates/reporteria/*`, `static/js/reporteria.js`.

---

## 22. Fidelización

**Objetivo:** el cliente acerca el celular a un sticker NFC, se abre una página y, si el teléfono ya lo recuerda, queda en la lista de la cajera. Ella suma 1, 2 o 3 puntos con los botones 8, 12 y 16. El superusuario ve cuentas, movimientos y configuración. La cajera solo entra si se le asigna el permiso de caja.

**Permisos:** padre `fideliza` (módulo completo: clientes, movimientos, premios, stickers, códigos). Hijo `fideliza.vender` (caja: lista de espera, sumar y canjear). El rol `superusuario` entra con `*`. El permiso de caja no se asigna solo: se marca en Config → Accesos.

**Página del cliente:** `/f/<token>` (token largo del sticker, sin login). Sin cookie: «Crear cuenta» (nombre, RUT, correo y una aceptación: las bases del programa) o «Ya tengo cuenta» (RUT + código de un uso). La casilla muestra la frase configurada y el texto legal completo. Con cookie: «Cargando» y una sola espera. La primera alta no entra a la cola. Cookie `fideliza_cli`, HttpOnly, cerca de un año, renovada en cada acercamiento. El chip guarda esa URL fija; lo que caduca es el turno (30 minutos o al aceptar). La cuenta y el saldo son los mismos en todas las sucursales.

**Caja:** `/fideliza/caja`. Primero se elige la sucursal (un cartel por local). La lista muestra solo a quien acercó el teléfono en ese local, con nombre, correo y saldo. Arriba dice qué usuario de la sesión está registrando, y abajo el historial de esa sucursal con el mismo dato. Un cliente no aparece dos veces. No se puede sumar de nuevo antes del plazo (por RUT, parte en 60 minutos, se cambia en configuración). Canjear no usa ese plazo. Quitar de la lista no suma puntos.

**Administración:** `/fideliza/` inicio; `/fideliza/clientes` y ficha con acumulaciones, canjes y anulaciones; `/fideliza/config` bases legales, diseño del correo, botones, premios, minutos y stickers. El código de recuperación lo genera el administrador en la ficha, dura 10 minutos y sirve una vez. Cinco intentos fallidos bloquean el RUT 15 minutos.

**Textos:** en configuración, el permiso `fideliza` edita la frase y el documento de las bases del programa. El editor parte contraído y se abre con Editar. En la página pública se leen antes de marcar la casilla. El mismo editor arma el correo (imagen subida o por URL, enlace, botón, columnas, tabla, salto de página y HTML). Al hacer clic en una imagen se puede arrastrar, alinear, agrandar o achicar. Las imágenes quedan en `uploads/fideliza/` y se sirven en `/fideliza/correo-img/<archivo>`. Dentro del correo van embebidas para que se vean sin abrir el sitio.

**Correo:** al acreditar, canjear o anular, con `utils/mail_smtp.py` (remitente Huentelauquen). Sale cuando la cajera acepta. Si hay un diseño guardado, se usa ese: los datos del movimiento entran con `{{nombre}}`, `{{fecha}}`, `{{sucursal}}`, `{{movimiento}}`, `{{detalle}}`, `{{puntos}}`, `{{saldo}}` y `{{premios}}`. Si no hay diseño, el correo automático lleva fecha Chile, detalle, puntos, saldo y cuánto falta para cada premio activo. En configuración, «Color de la franja» cambia la barra superior (parte en rojo) tanto en el diseño guardado como en el correo automático. Desde configuración se puede enviar una prueba. Si el envío falla, los puntos quedan y la ficha permite reenviar.

**Excel:** `/fideliza/exportar/clientes` y `/fideliza/exportar/movimientos` (permiso `fideliza`). El de movimientos acepta `?tag=` para una sucursal. Botones en Clientes y en la caja.

**Tablas:** `fideliza_tag`, `fideliza_cliente`, `fideliza_espera`, `fideliza_movimiento`, `fideliza_opcion`, `fideliza_premio`, `fideliza_config`, `fideliza_codigo`, `fideliza_recup_intento`. Se crean al abrir el módulo (`asegurar_esquema`) y el SQL está en `docs/QUERY_CAMBIOS_PRODUCCION.sql`.

**Archivos:** `routes/fideliza_routes.py`, `utils/fideliza_db.py`, `utils/fideliza_html.py`, `utils/fideliza_mail.py`, `templates/fideliza/*`, `static/js/fideliza_editor.js`.

---

*Al agregar un módulo: nueva sección en este índice + detalle (rutas, datos, reglas, archivos).*

---

## 23. Consultas IA

**Para qué:** el directorio escribe una pregunta sobre ventas («¿cuánto vendimos la semana pasada?», «compara Esc.Militar año pasado vs este año, qué bajó») y Claude arma un reporte con cifras, tabla y hallazgos.

| Pieza | Archivo |
|-------|---------|
| Rutas | `routes/consultas_routes.py` → `/consultas/`, `POST /consultas/preguntar`, `GET /consultas/<id>` |
| Herramientas de datos | `utils/consultas_datos.py` (`catalogo`, `ventas`, `comparar_periodos`, `ticket_promedio`, `ventas_por_horario`, `promociones`); `empresa=comercial\|agricola` en ventas/comparar/catálogo; horario y promos reutilizan `services/ventas_horario_service.py` y `services/promos_vs_individual_service.py` (máx. 190 días); horario separa unidades en combo / sueltas por boleta según `RECETAS_PROMO` |
| Proyectos | Pestaña Proyectos (permiso `consultas.proyectos`): `utils/consultas_proyectos.py` (hilos, contexto, resumen automático), `utils/consultas_gestion.py` (estado_resultados, detalle_cuentas, fabrica_empanadas, calcular), rutas `/consultas/proyectos…`, `static/js/consultas_proyectos.js`; tablas `consultas_proyecto`, `consultas_proyecto_msg` |
| Empresa | Botones Comercial / Agrícola en la pantalla → `empresa` en `POST /consultas/preguntar`; empresa por defecto de las herramientas (`ejecutar_herramienta(..., empresa_defecto)`) |
| Conversación con Claude | `utils/consultas_ia.py` (API Messages con tool use; modo simulación) |
| Historial y gasto | `utils/consultas_db.py` → tabla `consultas_ia` (se crea sola) |
| Pantalla | `templates/consultas/index.html`, `static/js/consultas.js` (markdown con marked + DOMPurify) |
| Permiso | `consultas` (catálogo); superusuario lo tiene por `*`; asignar a `directorio` en Centro de Accesos |

**Cómo funciona:** Claude **no** ve la base ni escribe SQL. Recibe la pregunta y 4 herramientas; la app ejecuta las que pida (solo lectura, sobre la caché del **resumen de ventas**: mismas cifras que el dashboard) y le devuelve resultados agregados (máx. 60 filas). Montos NETO sin IVA. Máx. 8 llamadas a herramientas por pregunta.

**Modo simulación:** sin `ANTHROPIC_API_KEY` (o `CONSULTAS_SIMULAR=1`) responde con reglas simples usando las mismas herramientas; sin costo; muestra el costo estimado si fuera real.

**Costos (precios 2026-11, `PRECIOS` en `consultas_ia.py`):** Sonnet 5.5 USD 2 / 10 por millón de tokens (entrada / salida). Pregunta típica ≈ 10–30 mil tokens de entrada y ≈ 1–3 mil de salida → ≈ USD 0,03–0,10. Se guarda tokens y costo de cada consulta.

**Controles:** `CONSULTAS_TOPE_USD_MES` (default 30) y `CONSULTAS_MAX_DIA_USUARIO` (default 40). Cada usuario ve su historial; superusuario ve todos.

**Créditos de API:** el plan Team incluye USD 20 por asiento Standard al mes (2 asientos = USD 40), sin acumulación. Se reclaman en claude.ai → Configuración de administración → Facturación → «API credits» → vincular la organización de la consola (requiere plan activo hace ≥ 7 días). La clave se crea en platform.claude.com → API keys y va en las variables de entorno de cPanel.

**Agregar una herramienta:** definirla en `HERRAMIENTAS` (JSON Schema) y en `_FUNCIONES` de `consultas_datos.py`; devolver datos agregados y acotados.
