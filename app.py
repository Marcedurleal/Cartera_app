import io
import logging
from copy import copy
from datetime import date, datetime

import pandas as pd
import streamlit as st
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill

# --------------------- CONFIGURACIÓN INICIAL ---------------------
st.set_page_config(page_title="Saldos APP", layout="wide")

st.markdown(
    """
<h1 style='text-align: center;'>📊 Saldos App – Base saldos ➜ Plantilla de carga</h1>
<p style='text-align: center; font-size: 18px;'>
Sube el Excel <b>base_saldos</b> y genera la hoja <b>Carga saldos</b> lista para subir al sistema.
</p>
""",
    unsafe_allow_html=True,
)

log_messages = []


def log(msg, level="info"):
    log_messages.append((level, msg))
    getattr(logging, "error" if level == "error" else "warning" if level == "warning" else "info")(msg)


# --------------------- PARÁMETROS DEL NEGOCIO ---------------------
COLUMNAS_PLANTILLA = [
    "Predio", "Fecha desde", "Fecha corte contable", "Total", "Saldo a favor",
    "Administracion", "Intereses Mora", "Parqueaderos", "Sanciones",
    "Extraordinarias", "Abogados", "Otros",
]
CONCEPTOS = COLUMNAS_PLANTILLA[5:]

# Cuenta PUC (columnas c_XXXXXXXX de la hoja Cartera) -> concepto de la plantilla.
# Deducido comparando base_saldos con Plantilla_saldos_20261201 (cuadra al peso en los 433 predios).
MAPEO_CUENTAS = {
    "13050501": "Administracion",   # ADMINISTRACION
    "13050502": "Intereses Mora",   # INTERESES DE MORA
    "13050503": "Parqueaderos",     # ZONA VEHICULAR
    "13050506": "Parqueaderos",     # PARQUEADEROS SALDOS INICIALES
    "13050511": "Parqueaderos",     # PARQUE. VISITANTES
    "13050512": "Parqueaderos",     # BICICLETAS
    "13050513": "Parqueaderos",     # ZONA DE MOTO
    "13050508": "Sanciones",        # SANCION INASISTENCIA ASAMBLEA
    "13050520": "Sanciones",        # MULTAS
    "13050504": "Extraordinarias",  # EXTRAORDINARIA 2023
    "13050505": "Extraordinarias",  # EXTRAORDINARIA CUOTA PUERTAS
    "13050514": "Abogados",         # HONORARIOS ABOGADOS
    "13050516": "Abogados",         # DEMANDAS
    "13050507": "Otros",            # FONDO DE IMPREVISTOS COEFICIENTE
    "13050509": "Otros",            # SALON COMUNAL
}
# Códigos de la base que no se cargan (1001 = cuenta de anticipos sin predio real).
CODIGOS_EXCLUIR_DEFECTO = "1001"
# Códigos que cambian de número en el sistema (base -> sistema).
EQUIVALENCIAS_DEFECTO = pd.DataFrame({"codigo_base": [20101], "predio_sistema": [50101]})

FORMATO_MONEDA = r"\$\ #,##0.00;[Red]\-\$\ #,##0.00"
FORMATO_FECHA = "dd/mm/yyyy"


# --------------------------- FUNCIONES ---------------------------
def leer_cartera(archivo):
    """Lee la hoja Cartera detectando la fila donde está el encabezado 'codigo'."""
    hojas = pd.ExcelFile(archivo).sheet_names
    hoja = next((h for h in hojas if h.strip().lower() == "cartera"), None)
    if hoja is None:
        raise ValueError(f"No se encontró la hoja 'Cartera'. Hojas disponibles: {hojas}")
    crudo = pd.read_excel(archivo, sheet_name=hoja, header=None)
    fila_enc = next(
        (i for i in range(min(10, len(crudo)))
         if crudo.iloc[i].astype(str).str.strip().str.lower().eq("codigo").any()),
        None,
    )
    if fila_enc is None:
        raise ValueError("No se encontró la columna 'codigo' en las primeras 10 filas de Cartera.")
    df = pd.read_excel(archivo, sheet_name=hoja, header=fila_enc)
    df.columns = [str(c).strip() for c in df.columns]
    # Nombres descriptivos de las cuentas (fila de arriba del encabezado), solo informativo
    nombres = {}
    if fila_enc > 0:
        for enc, desc in zip(crudo.iloc[fila_enc], crudo.iloc[fila_enc - 1]):
            if isinstance(enc, str) and enc.startswith("c_") and pd.notna(desc):
                nombres[enc[2:]] = str(desc)
    return df, nombres


def construir_saldos(df, mapeo, excluir, equivalencias, fecha_desde, fecha_corte):
    cols_cuenta = [c for c in df.columns if c.startswith("c_")]
    df = df[pd.to_numeric(df["codigo"], errors="coerce").notna()].copy()
    df["codigo"] = df["codigo"].astype(int)

    for c in cols_cuenta + ["anticipos", "total"]:
        df[c] = pd.to_numeric(df[c], errors="coerce").fillna(0)

    # Control: total de la base = suma de cuentas - anticipos
    descuadre = df[(df[cols_cuenta].sum(axis=1) - df["anticipos"] - df["total"]).abs() > 0.5]
    if not descuadre.empty:
        log(f"{len(descuadre)} códigos donde total ≠ suma de cuentas - anticipos: "
            f"{descuadre['codigo'].tolist()[:20]}", "warning")

    # Exclusiones
    excluidos = df[df["codigo"].isin(excluir)]
    if not excluidos.empty:
        log(f"Excluidos: {excluidos['codigo'].tolist()}")
    df = df[~df["codigo"].isin(excluir)]

    out = pd.DataFrame({"Predio": df["codigo"].values})
    out["Fecha desde"] = pd.Timestamp(fecha_desde)
    out["Fecha corte contable"] = pd.Timestamp(fecha_corte)

    # Total y saldo a favor a partir del total neto de la base
    total = df["total"].values
    out["Total"] = [max(t, 0) for t in total]
    out["Saldo a favor"] = [max(-t, 0) for t in total]

    # Conceptos agrupando cuentas
    for concepto in CONCEPTOS:
        out[concepto] = 0.0
    sin_mapeo = []
    for col in cols_cuenta:
        concepto = mapeo.get(col[2:])
        if concepto is None:
            if df[col].ne(0).any():
                sin_mapeo.append(col[2:])
            concepto = "Otros"
        out[concepto] = out[concepto].values + df[col].values
    if sin_mapeo:
        log(f"Cuentas sin homologar enviadas a 'Otros': {sin_mapeo}", "warning")

    # Si el predio queda con saldo a favor, los conceptos van en cero
    a_favor = out["Total"] == 0
    out.loc[a_favor, CONCEPTOS] = 0

    # Equivalencias de código base -> predio del sistema
    eq = {int(r.codigo_base): int(r.predio_sistema)
          for r in equivalencias.dropna().itertuples() if str(r.codigo_base).strip()}
    if eq:
        out["Predio"] = out["Predio"].replace(eq)
        log(f"Equivalencias aplicadas: {eq}")

    for c in ["Total", "Saldo a favor"] + CONCEPTOS:
        out[c] = out[c].round(0).astype("int64")

    out = out.sort_values("Predio").reset_index(drop=True)
    return out


def validar(out):
    errores = []
    suma = out[CONCEPTOS].sum(axis=1)
    malos = out[(out["Total"] > 0) & (suma != out["Total"] - out["Saldo a favor"])]
    if not malos.empty:
        errores.append(f"Conceptos no cuadran con Total - Saldo a favor en: {malos['Predio'].tolist()[:20]}")
    if (out[["Total", "Saldo a favor"]] < 0).any().any():
        errores.append("Hay valores negativos en Total o Saldo a favor.")
    dup = out[out["Predio"].duplicated()]["Predio"].tolist()
    if dup:
        errores.append(f"Predios duplicados: {dup}")
    return errores


def escribir_en_plantilla(out, archivo_plantilla):
    """Llena la hoja 'Carga saldos' de la plantilla del sistema, conservando formato e Instrucciones.
    Los predios se cruzan por código; los que no están en la base quedan en cero."""
    wb = load_workbook(archivo_plantilla)
    ws = wb["Carga saldos"]
    encabezados = [c.value for c in ws[1]][: len(COLUMNAS_PLANTILLA)]
    if encabezados != COLUMNAS_PLANTILLA:
        raise ValueError(f"Encabezados inesperados en la plantilla: {encabezados}")

    estilos = [copy(ws.cell(row=2, column=j)._style) for j in range(1, len(COLUMNAS_PLANTILLA) + 1)]
    predios_plantilla = []
    for r in range(2, ws.max_row + 1):
        v = ws.cell(row=r, column=1).value
        if v not in (None, ""):
            predios_plantilla.append(v)
    datos = out.set_index("Predio")

    def clave(v):
        try:
            return int(v)
        except (TypeError, ValueError):
            return v

    faltan_en_base = [p for p in predios_plantilla if clave(p) not in datos.index]
    sobran = [p for p in datos.index if p not in {clave(x) for x in predios_plantilla}]
    if faltan_en_base:
        log(f"Predios de la plantilla sin dato en la base (quedan en 0): {faltan_en_base}", "warning")
    if sobran:
        log(f"Predios de la base que NO están en la plantilla (no se cargan): {sobran}", "warning")

    # Limpiar filas y reescribir en el orden de la plantilla
    for r in range(2, ws.max_row + 1):
        for j in range(1, len(COLUMNAS_PLANTILLA) + 1):
            ws.cell(row=r, column=j).value = None
    for i, predio in enumerate(predios_plantilla, start=2):
        k = clave(predio)
        fila = datos.loc[k] if k in datos.index else None
        valores = [predio]
        if fila is not None:
            valores += [fila[c] for c in COLUMNAS_PLANTILLA[1:]]
        else:
            valores += [out["Fecha desde"].iloc[0], out["Fecha corte contable"].iloc[0]] + [0] * 9
        for j, v in enumerate(valores, start=1):
            cell = ws.cell(row=i, column=j)
            cell._style = copy(estilos[j - 1])
            cell.value = v.to_pydatetime() if isinstance(v, pd.Timestamp) else (int(v) if j > 3 else v)
            if j in (2, 3):
                cell.number_format = FORMATO_FECHA
            elif j > 3:
                cell.number_format = FORMATO_MONEDA
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def escribir_nuevo(out):
    """Genera el archivo desde cero con la misma estructura de la plantilla."""
    wb = Workbook()
    ws = wb.active
    ws.title = "Carga saldos"
    ws.append(COLUMNAS_PLANTILLA)
    relleno = PatternFill("solid", fgColor="FF56357A")
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFFFF")
        c.fill = relleno
        c.alignment = Alignment(horizontal="center")
    for fila in out.itertuples(index=False):
        ws.append([fila[0], fila[1].to_pydatetime(), fila[2].to_pydatetime()] + [int(x) for x in fila[3:]])
    for row in ws.iter_rows(min_row=2):
        row[1].number_format = row[2].number_format = FORMATO_FECHA
        for c in row[3:]:
            c.number_format = FORMATO_MONEDA
    for letra, ancho in zip("ABCDEFGHIJKL", [12, 14, 20, 16, 16, 16, 16, 16, 14, 16, 14, 14]):
        ws.column_dimensions[letra].width = ancho
    ws.freeze_panes = "A2"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# --------------------------- BARRA LATERAL ------------------------
hoy = date.today()
with st.sidebar:
    st.header("⚙️ Parámetros")
    fecha_desde = st.date_input("Fecha desde", value=hoy.replace(day=1), format="DD/MM/YYYY")
    fecha_corte = st.date_input("Fecha corte contable", value=hoy.replace(day=1), format="DD/MM/YYYY")
    excluir_txt = st.text_input("Códigos a excluir (separados por coma)", CODIGOS_EXCLUIR_DEFECTO)
    st.caption("Equivalencias código base ➜ predio del sistema")
    equivalencias = st.data_editor(EQUIVALENCIAS_DEFECTO, num_rows="dynamic", key="eq",
                                   use_container_width=True)
    with st.expander("Homologación de cuentas ➜ conceptos"):
        mapeo_df = st.data_editor(
            pd.DataFrame({"cuenta": list(MAPEO_CUENTAS), "concepto": list(MAPEO_CUENTAS.values())}),
            column_config={"concepto": st.column_config.SelectboxColumn(options=CONCEPTOS, required=True)},
            num_rows="dynamic", key="mapeo", use_container_width=True,
        )

excluir = [int(x) for x in excluir_txt.replace(";", ",").split(",") if x.strip().isdigit()]
mapeo = {str(r.cuenta).strip(): r.concepto for r in mapeo_df.dropna().itertuples()}

# -------------------------- CARGA DE ARCHIVOS ---------------------
col1, col2 = st.columns(2)
with col1:
    archivo_base = st.file_uploader("📥 base_saldos (.xlsx)", type=["xlsx"])
with col2:
    archivo_plantilla = st.file_uploader(
        "📄 Plantilla descargada del sistema (opcional)", type=["xlsx"],
        help="Si la subes, se llena respetando sus predios, orden, formato y la hoja Instrucciones.",
    )

if archivo_base is not None:
    try:
        cartera, nombres_cuentas = leer_cartera(archivo_base)
        log(f"Cartera leída: {len(cartera)} filas ✔")
    except Exception as e:
        st.error(f"❌ {e}")
        st.stop()

    faltantes = [c for c in ["codigo", "anticipos", "total"] if c not in cartera.columns]
    if faltantes:
        st.error(f"❌ La hoja Cartera no tiene las columnas: {faltantes}")
        st.stop()

    if fecha_desde > fecha_corte:
        st.warning("⚠ La fecha desde es posterior a la fecha de corte.")

    saldos = construir_saldos(cartera, mapeo, excluir, equivalencias, fecha_desde, fecha_corte)
    errores = validar(saldos)
    for e in errores:
        st.error("❌ " + e)
        log(e, "error")
    if not errores:
        st.success(f"✔ {len(saldos)} predios generados. Todos cuadran (conceptos = Total − Saldo a favor).")

    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Predios", len(saldos))
    m2.metric("Total cartera", f"${saldos['Total'].sum():,.0f}")
    m3.metric("Saldos a favor", f"${saldos['Saldo a favor'].sum():,.0f}")
    m4.metric("Predios con saldo a favor", int((saldos["Saldo a favor"] > 0).sum()))

    st.subheader("📄 Carga saldos")
    st.dataframe(
        saldos, use_container_width=True, hide_index=True,
        column_config={
            "Fecha desde": st.column_config.DateColumn(format="DD/MM/YYYY"),
            "Fecha corte contable": st.column_config.DateColumn(format="DD/MM/YYYY"),
            **{c: st.column_config.NumberColumn(format="$%d") for c in ["Total", "Saldo a favor"] + CONCEPTOS},
        },
    )

    with st.expander("Resumen por concepto"):
        st.dataframe(saldos[["Total", "Saldo a favor"] + CONCEPTOS].sum().rename("Valor").to_frame(),
                     use_container_width=True)

    # ------------------------ DESCARGA -------------------------
    try:
        if archivo_plantilla is not None:
            contenido = escribir_en_plantilla(saldos, archivo_plantilla)
            log("Plantilla del sistema diligenciada ✔")
        else:
            contenido = escribir_nuevo(saldos)
            log("Archivo generado desde cero ✔")
        nombre = f"Plantilla_saldos_{fecha_corte.strftime('%Y%m%d')}.xlsx"
        st.download_button("📥 Descargar plantilla de saldos", contenido, nombre,
                           "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                           type="primary")
    except Exception as e:
        st.error(f"❌ Error generando el Excel: {e}")
        log(str(e), "error")

# -------------------- LOGS --------------------
with st.sidebar:
    st.header("📝 Registro del proceso")
    for level, msg in log_messages:
        {"error": st.error, "warning": st.warning}.get(level, st.info)(msg)
