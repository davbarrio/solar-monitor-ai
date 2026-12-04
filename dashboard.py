"""Panel local 127.0.0.1:8503, sin acceso público ni contraseñas externas."""
import time
from datetime import datetime, timedelta
import pandas as pd
import streamlit as st

from solar_core import DB_PATH, db_connect, latest_sample, recent_samples, summary, daily_records, now_str, load_config

st.set_page_config(page_title="Monitor Solar IA", page_icon="☀️", layout="wide")
st.title("☀️ Monitor Solar IA · SOFAR HYD 5000-EP")
cfg = load_config()
st.caption(f"Monitorización local en GEEKOM · Registrador {cfg['logger_ip']} · Lecturas de solo lectura")
if not DB_PATH.exists():
    st.warning("Todavía no hay datos. Ejecuta primero el monitor.py --once o inicia el monitor 24/7.")
    st.stop()

db = db_connect()
last = latest_sample(db)
if not last:
    st.info("La base de datos existe pero todavía no contiene mediciones.")
    st.stop()

col1, col2 = st.columns([3, 1])
with col1:
    st.caption(f"Última lectura: {now_str(last['ts'])}")
with col2:
    if st.button("Actualizar datos"):
        st.rerun()
lag = int(time.time() - last["ts"])
if lag > max(900, 3 * cfg["poll_seconds"]):
    st.error(f"Datos atrasados: última lectura hace {lag//60} minutos. Revisa el monitor y el registrador.")
else:
    st.success("Lecturas recientes disponibles")

c1, c2, c3, c4, c5 = st.columns(5)
def label(v, unit="", decimals=0):
    return "—" if v is None else f"{v:,.{decimals}f}{unit}".replace(",", " ")
c1.metric("Solar", label(last["pv_total_w"], " W"))
c2.metric("Consumo", label(last["load_w"], " W"))
c3.metric("Red (importación +)", label(-last["grid_signed_w"] if last["grid_signed_w"] is not None else None, " W"))
c4.metric("Batería", label(last["battery_soc"], " %"))
c5.metric("Tensión red", label(last["grid_v"], " V", 1))

periodo = st.selectbox("Periodo", ["Últimas 24 horas", "Últimos 7 días", "Últimos 30 días"], index=0)
days = 1 if periodo.startswith("Últimas 24") else 7 if "7 días" in periodo else 30
rows = recent_samples(db, int(time.time() - days * 86400))
if rows:
    df = pd.DataFrame(rows)
    df["Hora"] = df["ts"].apply(lambda ts: datetime.fromtimestamp(ts))
    df["Importación red (W)"] = -df["grid_signed_w"]
    df = df.set_index("Hora")
    st.subheader("Producción y consumo")
    st.line_chart(df.rename(columns={"pv_total_w":"Solar (W)","load_w":"Consumo (W)"})[["Solar (W)","Consumo (W)","Importación red (W)"]])
    st.subheader("Batería y red")
    left, right = st.columns(2)
    with left:
        st.line_chart(df.rename(columns={"battery_soc":"Batería (%)"})[["Batería (%)"]])
    with right:
        st.line_chart(df.rename(columns={"grid_v":"Tensión (V)"})[["Tensión (V)"]])
else:
    st.info("Todavía no hay suficientes mediciones para dibujar las gráficas.")

st.subheader("Resumen diario")
day = st.date_input("Fecha", value=datetime.now().date())
s = summary(db, day.isoformat())
cols = st.columns(4)
for i, (k, title) in enumerate((
    ("pv_today_kwh", "Energía solar"), ("load_today_kwh", "Consumo"),
    ("import_today_kwh", "Importación red"), ("export_today_kwh", "Exportación"),
)):
    cols[i].metric(title, label(s[k], " kWh", 2))
st.caption(f"{s['readings']} lecturas · Contadores Modbus; contrastar con SOLARMAN durante las primeras 24 h")

st.subheader("Producción solar por día (histórico disponible)")
# Máximo del contador diario cuando fue leído; no sumamos potencias instantáneas.
hist = pd.read_sql_query("SELECT ts, pv_today_kwh FROM samples WHERE pv_today_kwh IS NOT NULL ORDER BY ts ASC", db)
if not hist.empty:
    hist["Fecha"] = hist["ts"].apply(lambda ts: datetime.fromtimestamp(ts).strftime("%Y-%m-%d"))
    daily = hist.groupby("Fecha", as_index=True)["pv_today_kwh"].max().tail(30)
    st.bar_chart(daily.rename("Producción (kWh)"))
else:
    st.info("Esperando lecturas de los contadores diarios.")

with st.expander("🤖 Asesor energético — balance diario y comparaciones", expanded=False):
    st.write("Cálculos y recomendaciones basados en SQLite local. Qwen selecciona prioridades; no inventa cifras ni actúa sobre el inversor.")
    if st.button("Analizar mi instalación y dar recomendaciones"):
        from asesor_energetico_v14 import generar_informe
        with st.spinner("Calculando el balance diario y consultando Qwen local..."):
            hechos, informe, consejos = generar_informe(db, cfg, last, usar_qwen=True)
        st.markdown("#### Balance y comparaciones calculados por Python")
        st.markdown(informe.replace("\n", "\n\n"))
        st.markdown("#### Priorización de recomendaciones con Qwen")
        st.markdown(consejos.replace("\n", "\n\n"))
        st.caption("Compara días a la misma hora, solo con suficientes muestras. Los contadores de consumo, red y exportación siguen pendientes de contraste con SOLARMAN.")

st.subheader("Incidencias y recuperaciones")
events = pd.read_sql_query("SELECT ts, kind, level, message, is_recovery FROM events ORDER BY ts DESC LIMIT 100", db)
if not events.empty:
    events["Fecha y hora"] = events["ts"].apply(lambda ts: now_str(ts))
    events["Tipo"] = events["kind"]
    events["Estado"] = events["is_recovery"].map({0: "Alerta", 1: "Recuperación"})
    st.dataframe(events[["Fecha y hora", "Tipo", "Estado", "message"]], hide_index=True, use_container_width=True)
    actual_alerts = events[events["is_recovery"] == 0].copy()
    if not actual_alerts.empty:
        actual_alerts["Día"] = actual_alerts["ts"].apply(lambda ts: datetime.fromtimestamp(ts).strftime("%Y-%m-%d"))
        st.caption("Incidencias por día (sin contar recuperaciones)")
        st.bar_chart(actual_alerts.groupby("Día").size().rename("Número de incidencias"))
else:
    st.info("Todavía no se han registrado incidencias.")

st.subheader("Exportación de datos")
if rows:
    output = pd.DataFrame(rows).to_csv(index=False).encode("utf-8-sig")
    st.download_button("Exportar mediciones del periodo a CSV", output, "solar.csv", "text/csv")
st.info("Panel accesible solamente desde este equipo (127.0.0.1). No expongas el puerto a Internet.")
db.close()
