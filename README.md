# SolarMonitor AI — Local energy monitoring

![SolarMonitor AI branding](docs/images/banner-dark.png)

![Python](https://img.shields.io/badge/Python-3.13-3776AB) ![Release](https://img.shields.io/badge/version-1.4.1-0E7490) ![Local%20AI](https://img.shields.io/badge/AI-Ollama%20%2F%20Qwen-7755AA) ![Storage](https://img.shields.io/badge/storage-SQLite-168E98)
[![Offline tests](https://github.com/davbarrio/solar-monitor-ai/actions/workflows/tests.yml/badge.svg)](https://github.com/davbarrio/solar-monitor-ai/actions/workflows/tests.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

Monitorización fotovoltaica local de solo lectura con Python, SQLite, Streamlit, Telegram y Ollama/Qwen. Proyecto personal de ingeniería de sistemas, integración IoT y desarrollo asistido por IA. La instalación original se ha desplegado y probado en un mini PC con un SOFAR HYD 5000-EP y un registrador SOLARMAN LSW3. Esta distribución pública reúne la base y las mejoras hasta v1.4.1; no es una copia del sistema de producción.

## Funcionalidades

- Lectura periódica de potencia FV, consumo, batería y red mediante Modbus (función 03).
- Histórico SQLite, gráficas Streamlit, exportación de histórico.
- Detección de anomalías con reglas deterministas, comparación de consumo nocturno y comprobación de SOC.
- Informes diarios y bajo demanda; Qwen local opcional para priorizar recomendaciones.
- Telegram con varios chats, gráficos y bot de consultas autorizado.
- La alerta de rendimiento FV basada en meteorología está desactivada de fábrica; necesita datos y configuración contrastados.

## Demostración visual / Visual demo

**Datos sintéticos:** las visualizaciones de energía se han generado con lecturas ficticias. La vista general es una composición explicativa, no una captura de Streamlit. Las imágenes de marca son ilustraciones promocionales.

### Visión general de la energía

![Visualización de demostración con datos ficticios](docs/images/dashboard-demo.png)

### Gráfica de producción y consumo

Generada mediante la función de gráficas del proyecto con datos sintéticos.

![Gráfica generada por el proyecto](docs/images/solar-chart-demo.png)

### Asesor energético

Extracto de la salida de Python con datos ficticios; no se ha consultado Qwen en esta demostración. [Informe completo](docs/demo-report.txt).

![Extracto de informe energético sintético](docs/images/advisor-demo.png)

### Telegram

Fragmentos recortados de notificaciones reales, sin identificadores, horas ni mediciones.

![Menú de comandos Telegram](docs/images/telegram-commands.png)

![Notificación de recuperación](docs/images/telegram-recovery.png)

### Interfaz real del asesor

Fragmento de la interfaz Streamlit, sin lecturas del domicilio.

![Controles reales del asesor energético](docs/images/advisor-controls-real.png)

## Arquitectura

![Ilustración conceptual de la arquitectura](docs/images/system-architecture-illustrated.png)

Ilustración promocional del sistema: Qwen recibe contexto preparado por Python, no consulta directamente SQLite. La etiqueta «Open source» del gráfico representa una intención de distribución; todavía no se ha seleccionado una licencia. Revisar la licencia antes de publicar esta ilustración.

[Diagrama técnico de referencia](docs/images/system-architecture.png)

### Flujo funcional

![Flujo desde adquisición a notificaciones](docs/images/end-to-end-workflow.png)

La IA prioriza recomendaciones calculadas por Python; no controla el inversor. El diagrama es conceptual: el monitor evalúa las alertas independientemente del dashboard. [Fuentes SVG](docs/images/system-architecture.svg) · [Flujo SVG](docs/images/end-to-end-workflow.svg).

## Identidad visual

[Logotipo principal](docs/images/brand-emblem.png) · [Banner claro](docs/images/banner-light.png) · [Banner panorámico alternativo](docs/images/banner-alternative.png) · [Identidad alternativa](docs/images/brand-alternative.png). Ilustraciones promocionales, no capturas del software.

## Instalación (Windows / PowerShell)

Requiere Python 3.11 o posterior con dependencias compatibles. La reconstrucción se ha comprobado con Python 3.13; otros entornos no se han probado aquí. Ejecutar desde la carpeta del repositorio:

```powershell
py -3 -m venv .venv
& .\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item config.example.json config.json
Copy-Item .env.ejemplo .env
```

Editar `config.json` con la IP LAN y el número de serie del registrador real. La IP 192.0.2.10 y el serial 0 son marcadores ficticios. Verificar el mapa de registros y el signo de importación antes de confiar en las métricas. No exponer Modbus a Internet. Para probar una lectura:

```powershell
& .\.venv\Scripts\python.exe monitor.py --once
& .\.venv\Scripts\python.exe -m streamlit run dashboard.py --server.address 127.0.0.1 --server.port 8503
```

Panel: http://127.0.0.1:8503. En una segunda terminal, iniciar `monitor.py` sin `--once` para monitorización continua. Para arranque automático, crear una tarea Windows que ejecute el Python del entorno con argumento `monitor.py`, directorio de trabajo del repositorio y sin permitir instancias duplicadas. El panel es independiente.

## Telegram (opcional)

Crear un bot con @BotFather, iniciar una conversación con él y editar `.env` con el token y los chats autorizados. Se admiten IDs separados por comas. Para comandos en grupos, configurar `TELEGRAM_ALLOWED_USER_IDS` con los IDs de usuarios autorizados; no confiar solo en la pertenencia al grupo. Activar `telegram_enabled` en `config.json`. Ejecutar `PROBAR_TELEGRAM.bat` antes del proceso permanente. Iniciar `BOT_COMANDOS_TELEGRAM.py` en un proceso separado; solo un consumidor de getUpdates por bot. Comandos: `/start`, `/ayuda`, `/estado`, `/informe`, `/grafica`.

## IA local (opcional)

Instalar Ollama y ejecutar `ollama pull qwen3:0.6b`. Activar `ai_enabled` en la configuración. La API solo admite localhost. Qwen no controla el inversor: las comparaciones y reglas se calculan con Python. Las respuestas y recomendaciones requieren revisión; sin IA sigue disponible el informe calculado. El asesor mantiene el modelo cargado; vigilar RAM y temperatura.

## Archivos

| Archivo | Función |
|---|---|
| `monitor.py` | Bucle de adquisición y alertas |
| `solar_core.py` | Registros, SQLite y reglas base |
| `dashboard.py` | Panel web Streamlit |
| `notificaciones.py` | Mensajes, gráficas y análisis local |
| `analisis_solar.py` | Contexto y comparativas energéticas |
| `alertas_inteligentes_v12.py` | Reglas avanzadas y meteorología opcional |
| `asesor_energetico_v14.py` | Informe interpretativo v1.4.1 |
| `INFORME_MANUAL_IA.py` | Informe bajo demanda |
| `BOT_COMANDOS_TELEGRAM.py` | Bot interactivo |
| `EXPORTAR_HISTORICO_SOLAR.py` | Exportación local de datos |
| `telegram_configurar.py` | Configuración y pruebas de Telegram |
| `tests/` | Pruebas unitarias con datos sintéticos |

## Pruebas

```powershell
& .\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

12 pruebas pasaron en la reconstrucción inicial (Python 3.13, hardware y servicios simulados). La corrección posterior del cálculo de antigüedad se validó en la instalación original mediante el panel web y el bot de Telegram; el parche incluye una prueba de regresión adicional. No se ha repetido una prueba integral en el inversor, Telegram ni Ollama reales. Los lanzadores Windows se han generalizado, pero no se han ejecutado en Windows en esta revisión.

## Privacidad y limitaciones

No publicar `.env`, `config.json`, bases de datos, logs, exportaciones ni capturas con información privada. `.gitignore` excluye estos archivos. La lectura y la IA son locales; Telegram implica transferir los mensajes a su servicio, y la meteorología opcional consulta Open-Meteo con las coordenadas configuradas. No publicar Streamlit directamente en Internet sin autenticación. No es software oficial de SOFAR ni SOLARMAN y no constituye una protección eléctrica ni un diagnóstico profesional. Compatibilidad con otros inversores no confirmada. Multichat no garantiza reintentos por destinatario cuando hay una entrega parcial.

## Desarrollo y créditos

Desarrollo asistido por IA, con definición de requisitos, integración, pruebas en instalación real y operación por el responsable del proyecto. Reconstrucción v1.4.1 a partir de los paquetes históricos, con configuración de ejemplo, lanzadores relativos y pruebas offline ajustadas. No se han incorporado cambios manuales posteriores que solo existan en el mini PC.

Referencias técnicas:
- [Mapa comunitario SOFAR G3](https://github.com/davidrapan/ha-solarman/blob/main/custom_components/solarman/inverter_definitions/sofar_g3.yaml)
- [Discusión técnica HYD-5000-EP](https://github.com/pablozg/freeds/issues/76)
- [pysolarmanv5](https://github.com/jmccrohan/pysolarmanv5)

Antes de distribuir públicamente, revisar licencias y atribuciones de terceros y elegir una licencia para las aportaciones propias. No se ha añadido una licencia de distribución sin autorización del titular. Las dependencias conservan sus licencias respectivas.

## Licencia

Este proyecto se distribuye bajo la licencia MIT.
Consulta el archivo [LICENSE](LICENSE) para más información.
