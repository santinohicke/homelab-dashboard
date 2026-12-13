# Homelab Telemetry Micro-Backend (Python 3)

Un microservicio de telemetría y operaciones diseñado para correr en servidores domésticos con **restricciones severas de hardware** (ej. Intel Core i3 con 3 GB de memoria RAM compartida).

---

## Principios de Diseño

1. **Cero Dependencias Externas (`zero-pip`)**:
   Implementado 100% sobre la biblioteca estándar de Python 3 (`http.server`, `sqlite3`, `subprocess`, `threading`, `socket`). No requiere `virtualenv`, `pip install` ni mantenimiento de librerías.
2. **Huella de Memoria Acotada (`~70 MB RSS`)**:
   Opera con ~70 MB de RAM RSS en producción (con telemetría, Radar IT y Radar de Eventos activos) y ~0% de CPU en reposo, holgado dentro de los 3 GB de RAM del host.
3. **Persistencia Eficiente (SQLite Time-Series)**:
   Registra muestras periódicas de hardware (CPU, RAM, temperatura y disco) en un archivo SQLite liviano (`metrics.db`). Incorpora auto-purga a los 30 días para mantener el tamaño del archivo por debajo de 5 MB.
4. **Integración Directa con Linux & Docker**:
   Inspecciona `/proc/stat`, `/proc/meminfo` y `/sys/class/thermal/` a nivel de kernel para mediciones precisas de hardware, e interactúa con el daemon de Docker (`docker logs`, `docker system prune`) de forma nativa.

---

## Endpoints de la API REST

### Telemetría & Sistema
| Método | Endpoint | Descripción |
| :--- | :--- | :--- |
| `GET` | `/api/v1/system` | Estado en vivo: CPU %, RAM usada/libre, temperatura °C, disco y uptime. |
| `GET` | `/api/v1/telemetry?range=24h` | Series temporales SQLite (`1h`, `24h`, `7d`, `30d`, `historic`). |
| `GET` | `/api/v1/tailscale` | Malla de nodos Tailscale WireGuard (`tailscale status --json`). |
| `GET` | `/api/v1/docker/logs?container=...&lines=40` | Streaming de logs en vivo. Soporta contenedores Docker y servicios nativos (`pihole-FTL`, `cloudflared` vía journalctl), purga secuencias de escape ANSI y devuelve estado nominal si el contenedor no existe. |

### Operaciones & Mantenimiento
| Método | Endpoint | Acción Ejecutada en el Servidor |
| :--- | :--- | :--- |
| `POST` | `/api/v1/actions/docker-prune` | Ejecuta `docker system prune -f` para liberar espacio de imágenes huerfanas. |
| `POST` | `/api/v1/actions/sqlite-vacuum` | Ejecuta `VACUUM` en SQLite para compactar y defragmentar metrics.db. |
| `POST` | `/api/v1/actions/renew-ssl` | Valida y renueva certificados SSL / Tailscale MagicDNS. |
| `POST` | `/api/v1/actions/speedtest` | Dispara medición manual inmediata de latencia ICMP/DNS y throughput. |
| `POST` | `/api/v1/actions/gfs-purge` | Aplica la política de retención GFS (7 diarios, 4 semanales, 1 mensual). |
| `POST` | `/api/v1/actions/morning-briefing` | Genera y despacha el resumen matutino ejecutivo de 3 líneas vía Push. |
| `POST` | `/api/v1/actions/flush-dns` | Purga la caché DNS de Pi-hole (`pihole restartdns`). |
| `POST` | `/api/v1/actions/backup` | Dispara el snapshot manual consistente (`sqlite3.backup`) de Vaultwarden, NPM y `metrics.db`. |
| `GET` | `/api/v1/docker/containers` | Lista real de contenedores Docker activos y estado sin exponer Portainer. |
| `POST` | `/api/v1/docker/restart` | Reinicio allowlisted de contenedores del homelab con verificación de código de salida. |
| `GET` | `/api/v1/weather` | Clima en vivo de Buenos Aires vía Open-Meteo (gratuito, sin API key). |
| `GET/POST`| `/api/v1/maintenance` | Consulta o activa/desactiva la bandera de modo mantenimiento (`maintenance.flag`). |
| `GET` | `/api/v1/cron/tasks` | Lista las tareas reales del host con estado y última ejecución registrada. |
| `GET` | `/api/v1/alerts` | Historial de alertas proactivas emitidas por `ntfy` y registradas en SQLite. |
| `GET` | `/api/v1/network/speedtest` | Historial de pruebas de velocidad y latencias de enlace WAN/DNS. |
| `GET` | `/api/v1/dropzone/items` | Lista elementos compartidos en el DropZone y portapapeles compartido. |
| `POST` | `/api/v1/dropzone/text` | Envía un texto o URL al portapapeles compartido del Homelab. |
| `POST` | `/api/v1/dropzone/upload` | Recibe archivos y fotos en el SSD del servidor para transferencias PC ↔ iPhone. |
| `GET` | `/api/v1/dropzone/download?id=...` | Descarga directa de archivos alojados en DropZone. |

### Backups & Auditoría de Seguridad
| Método | Endpoint | Descripción |
| :--- | :--- | :--- |
| `GET` | `/api/v1/backups` | Lista los archivos `.tar.gz` reales con tamaño legible y hash SHA-256. |
| `GET` | `/api/v1/backups/download?file=...` | Descarga directa de snapshots hacia el navegador web. |
| `GET` | `/api/v1/security/audit` | Escaneo local de puertos en escucha y auditoría de expiración SSL (TLS 1.3). |

### DNS & Adblock (Pi-hole FTL v6)
| Método | Endpoint | Descripción |
| :--- | :--- | :--- |
| `GET` | `/api/v1/pihole` | Telemetría en vivo: dominios en gravedad, consultas del día y porcentaje bloqueado. |
| `POST` | `/api/v1/pihole/pause` | Pausa el filtrado de publicidad durante 5 minutos para pruebas (`pihole disable 5m`). |
| `POST` | `/api/v1/pihole/resume` | Reanuda el filtrado DNS inmediatamente (`pihole enable`). |

### Agente Autónomo de Investigación IT & Pasantías (Gemini AI Zero-Billing)
| Método | Endpoint | Descripción |
| :--- | :--- | :--- |
| `GET` | `/api/v1/agent/findings` | Devuelve convocatorias reales ordenadas por fecha con objeto `stats` (totales, aplicados, pendientes, rechazados). |
| `GET` | `/api/v1/agent/status` | Devuelve el estado en tiempo real del recolector (`scanning: true/false`, progreso y últimos resultados). |
| `GET` | `/api/v1/agent/targets` | Lista de portales web y fuentes de empleo configuradas con sus intervalos. |
| `POST` | `/api/v1/agent/run` | Dispara el rastreo autónomo en segundo plano de forma no bloqueante (retorna 200 JSON inmediato). |
| `POST` | `/api/v1/agent/apply` | Marca una convocatoria como postulado (`is_applied = 1`, `is_read = 1`, `is_rejected = 0`). |
| `POST` | `/api/v1/agent/unapply` | Desmarca la postulación activa (`is_applied = 0`, `is_rejected = 0`). |
| `POST` | `/api/v1/agent/reject` | Registra el rechazo de una postulación (`is_rejected = 1`, `is_applied = 1`, `is_read = 1`). |
| `POST` | `/api/v1/agent/unreject` | Desmarca el rechazo volviendo la postulación a estado en espera (`is_rejected = 0`). |
| `POST` | `/api/v1/agent/mark-read` | Marca una oferta (`{"id": N}`) o todas (`{"all": true}`) como leídas. |
| `POST` | `/api/v1/agent/archive` | Archiva una oferta (`{"id": N}`) de la vista activa. |
| `POST` | `/api/v1/agent/targets` | Agrega un nuevo portal o URL con criterios personalizados de búsqueda. |
| `POST` | `/api/v1/agent/targets/toggle` | Pausa o activa el monitoreo periódico de un portal existente (`{"id": N}`). |
| `POST` | `/api/v1/agent/generate-doc` | Genera CV (1 página A4, ATS) o Cover Letter: la IA devuelve un plan JSON con contenido del perfil y una plantilla fija arma el HTML; el PDF lo renderiza el PC Bridge (Edge) si está online. |
| `POST` | `/api/v1/agent/save-doc` | Guarda modificaciones de texto/HTML en CV o Cover Letter y regenera el PDF vectorial vía Edge Headless. |
| `GET` | `/api/v1/agent/doc?id=...&type=cv\|cover_letter` | Consulta el HTML generado y representación binaria en Base64. |
| `GET` | `/api/v1/agent/download-doc?id=...&type=cv\|cover_letter` | Descarga directa del archivo PDF vectorial nativo (`application/pdf`). |
| `POST` | `/api/v1/agent/evaluate-match` | Calcula Match Score (0-100%), justificación y missing_skills para una vacante específica. |
| `POST` | `/api/v1/agent/evaluate-all-unscored` | Inicia en segundo plano la evaluación secuencial de todas las vacantes sin puntaje. |
| `POST` | `/api/v1/agent/verify` | Lee el aviso real de cada oferta activa y lo analiza con la cascada directa de Google Gemini (API gratuita); archiva las cerradas, full-time, fuera de CABA/GBA, que piden experiencia o título, o que no son de IT. |
| `GET` | `/api/v1/agent/top-companies` | Estado del monitor de Empresas Top: por empresa, grupo, links oficiales (empleo / estudiantes / LinkedIn), pasantías abiertas detectadas y última revisión. |
| `POST` | `/api/v1/agent/top-companies/scan` | Dispara en segundo plano la revisión de todas las empresas top (LinkedIn `f_C` + portales oficiales). |

### Radar de Eventos Tech presenciales (paquete `event_radar/`)
| Método | Endpoint | Descripción |
| :--- | :--- | :--- |
| `GET` | `/api/v1/events?category=` | Eventos futuros visibles, ordenados por fecha, con `counts` por categoría. Categoría inválida: 400. |
| `GET` | `/api/v1/events/sources` | Catálogo `event_sources` con salud de cada fuente. |
| `POST` | `/api/v1/events/sources` | Alta de fuente (tipo conocido, `https://`, IP pública, `robots.txt`). 201, 400 o 409. |
| `POST` | `/api/v1/events/sources/update` · `/delete` | Activar/desactivar o borrar una fuente; borrar no borra sus eventos. |
| `GET` | `/api/v1/events/health` | Conteos de fuentes ok, sin resultados y con error, y fuentes en alerta. |
| `GET` | `/api/v1/events/candidates` | Calendarios de Luma propuestos por auto-descubrimiento (aceptar o descartar por `POST`). |
| `POST` | `/api/v1/events/run` | Lanza una pasada en segundo plano (202) o 409 si ya hay una en curso. |
| `GET` | `/api/v1/events/run/status` | Estado y resumen de la última pasada. |
| `POST` | `/api/v1/events/dismiss` · `/undismiss` | Descarta un evento (no vuelve a mostrarse en las pasadas siguientes) o lo restaura. |
| `POST` | `/api/v1/events/register` · `/unregister` | Marca "Me inscribí" (pasa a `registered`) o lo devuelve a su categoría. |
| `GET` | `/api/v1/events/dismissed` | Lista de eventos descartados. |

El paquete vive junto a `api.py` y se importa de forma protegida: si falla, `/api/v1/events*` responde 503 y el resto de la API sigue igual. Usa solo la biblioteca estándar, tablas propias en `metrics.db` (`event_*`) y SQLite con `timeout=60`.

### Telemetría de Inteligencia Artificial (Observabilidad & Cuotas)
| Método | Endpoint | Descripción |
| :--- | :--- | :--- |
| `GET` | `/api/v1/ai/stats?range=24h` | Métricas reales de consumo Gemini: tokens consumidos hoy/histórico, límites RPD/RPM/TPM, curva Bézier multirrango (`24h`, `7d`, `30d`, `historic`) y countdown a reseteo UTC. |
| `POST` | `/api/v1/ai/test` | Ejecuta un test de diagnóstico de inferencia en vivo registrando latencia y tokens exactos consumidos en `ai_usage_logs`. |

### Pipeline de Ingesta Inteligente y Scraper Paralelo Multihilo
* **Extracción Concurrente (`ThreadPoolExecutor`)**: Conexión simultánea a los 12 portales mediante `as_completed(timeout=14)` con gestión resiliente de timeouts, reduciendo el tiempo de sondeo de 155s a <3s.
* **Deduplicacion Canonica de URLs y Vacantes (`canonicalize_job_url`, `normalize_job_key`)**:
  - Extraccion canonica del ID numerico de oferta en LinkedIn (`/jobs/view/<id>`) y purga de parametros de rastreo (`trackingId`, `refId`, `position`, `pageNum`).
  - Normalizacion lexica de claves compuestas (titulo y empresa) para erradicar registros redundantes en la base de datos persistente `metrics.db`.
* **Filtros Estrictos de Primera Oportunidad Laboral (`entry_level_label`, `has_experience_requirement`, `is_full_time_only`, `is_senior_role`)**:
  - Requisito obligatorio de senal explicita: Pasantia, Intern, Practicante, Part-Time / Media Jornada, Trainee o Primer empleo / estudiantes. Junior, Jr o Analyst por si solos **no** califican.
  - Texto normalizado sin tildes y regex con limites de palabra (`intern` no coincide con `Internal` / `International` / `Internet`).
  - Bloqueo de puestos que exigen experiencia previa (`2+ anos`, `3 years`, `experiencia comprobable`) o jornada completa sin declararse pasantia / intern / part-time (un Trainee full-time se descarta).
  - Descarte de cargos avanzados: Semi-Senior (SSR), Senior (SR), Lead, Staff, Principal, Director o Gerente siempre; Architect / Consultant / Manager solo si no es intern (ej. `Solution Architect Intern` es valido).
  - Trainee y Primer empleo exigen ademas que el puesto sea tech; QA es valido con prioridad menor a IA / Automation.
  - El post-check de la IA valida contra el candidato original (link) y no contra la modalidad que escribe el modelo.
* **Fuentes con estructura propia**: HiringRoom Campus (usa `job_type` real: `Pasantia` / `Full-time`), Get on Board (seniority `1 = Sin experiencia`), Computrabajo (listado server-rendered), portal de carreras de AD-CAP y LinkedIn (keywords de pasantia/intern, ya que el buscador publico ignora `f_JT` / `f_E`).
* **Prefiltrado Léxico, Restricción Universitaria y Ponderación (`priority_score`)**:
  - **Filtro Anti-Ruido y Anti-SSR**: Descarte automático en memoria (`NON_TECH_BLACKLIST`, `is_senior_role`, `is_full_time_only`) para erradicar puestos de jornada completa, roles intermedios (Semi-Senior), carreras no afines y botones de interfaz.
  - **Restricción Geográfica**: Descarte de puestos fuera de CABA / GBA salvo que sean 100% remotos (`OUT_OF_COUNTRY_BLACKLIST`).
  - **Paginación y Enlaces Limpios en LinkedIn**: Coincidencia obligatoria de `/jobs/view/` y ventana temporal estricta (`f_TPR=r604800`, últimos 7 días).
  - **Ponderación Técnica Ponderada**: Puntuación automática (`TECH_KEYWORDS` vía `has_term`, palabra completa) que ubica al inicio de la remesa evaluada por la IA las vacantes de IA/Automation, Data, desarrollo, cloud, redes y sistemas, priorizando pasantías, intern y part-time sobre trainee.
* **Evaluación Consolidada por Lotes**: Remesa de hasta 35 vacantes concurrentes evaluadas en una única inferencia LLM (`max_tokens=3500`, timeout=70s) contra el perfil real de Santino Hickethier.
* **Parser Híbrido de Recuperación Regex (`parse_agent_findings_json`)**: Extracción resiliente por coincidencia estructural de objetos JSON o viñetas Markdown (`Selected Candidate`, `PUESTO: ...`, `EMPRESA: ...`) si el modelo presenta preámbulos o formatos alternativos.
* **Enforcement de `responseMimeType: application/json`**: Obliga a los modelos de respaldo en la nube a generar JSON canónico sin Markdown exterior.

### Arquitectura de Inferencia Directa (Zero-Billing)
El backend implementa un despachador de inferencia (`execute_hybrid_ai`) que consulta exclusivamente la API directa de cuota gratuita de Google Gemini en cascada (`gemini-3.8-flash` -> `gemini-3.6-flash` -> `gemini-3.5-flash` -> `gemini-flash-lite-latest`), garantizando autonomía 24/7 sin depender de la PC de escritorio ni de sesiones CLI personales (el renderizado PDF vectorial en Edge sigue siendo opcional si el bridge local está disponible).

### Microservicios Complementarios en el Servidor
* **Tex AI RAG Server (`:3050`)**: Microservicio Next.js 16 containerizado (`tex-ai`) que orquesta un sistema RAG corporativo. Soporta inferencia multi-proveedor, validación de políticas en Python y rate limiting de 12 req/min por cliente.

---

## Despliegue en el Servidor

### 1. Ejecución en Producción (`~/infra/`) y Manual
En el servidor Lenovo la API corre en `~/infra/api.py` (junto al paquete `~/infra/event_radar/`) iniciada vía `start_api.sh` con logs en `~/infra/data/api.log` y base en `~/infra/data/metrics.db`. Para pruebas locales o despliegue genérico:
```bash
python3 /opt/homelab/backend/api.py
```

### 2. Plantilla de Servicio del Sistema (systemd)
Copiar el archivo de unidad provisto a systemd para que arranque automáticamente con el sistema y se reinicie ante fallos:
```bash
sudo cp backend/homelab-api.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now homelab-api
```

Verificar estado:
```bash
sudo systemctl status homelab-api
curl http://localhost:8088/api/v1/system
```

---

## Seguridad, Resiliencia y Rendimiento (Actualizado Diciembre 2026)
* **Zero-PHP**: Inmune a vulnerabilidades críticas de PHP/FastCGI (CVE-2026-109618 y CVE-2026-109619 / PHP2Shell) al estar implementado puramente en Python estándar sin módulos PHP.
* **Integridad TLS**: Validación estricta con almacén de certificados del sistema actualizado (`ca-certificates`) sin dependencia de CAs intermedias desconfiadas (incidente eMudhra).
* **Caché TTL Singleflight y SQLite WAL**: Respuestas compactas sin sangría, caché en memoria con invalidación en mutadores para subprocesos de sistema/Docker/red y commits por ítem en el filtro IA para evitar bloqueos de escritura en SQLite.


