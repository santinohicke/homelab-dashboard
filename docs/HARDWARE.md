# Especificaciones Técnicas del Hardware & Consumo

El Homelab está construido sobre una laptop Lenovo reutilizada con recursos acotados, seleccionada por su bajo consumo eléctrico continuo y operación silenciosa 24/7 sin entorno gráfico.

---

## 1. Ficha Técnica

| Componente | Especificación Detallada |
| :--- | :--- |
| **Modelo** | Laptop Lenovo (servidor headless, tapa cerrada con suspensión deshabilitada) |
| **Procesador (CPU)** | Intel Core i3 M 380 @ 2.53 GHz (2 Cores / 4 Threads, x86_64) |
| **Memoria (RAM)** | 3.0 GB físicos (~2.8 GiB utilizables) + 5.0 GiB Swap (`/swapfile`) |
| **Almacenamiento (SSD)** | 150 GB SSD (partición `/` en `/dev/sda3`) |
| **Interfaz de Red (NIC)** | Wi-Fi 2.4 GHz (`wlp3s0`, driver `ath9k`) + malla WireGuard (`tailscale0`) |
| **Sistema Operativo** | Ubuntu 22.04 LTS (kernel Linux 6.8 x86_64, headless) |

---

## 2. Operación en Hardware Acotado (3 GB RAM)

Para operar todos los servicios de forma estable dentro del límite de 3 GB de RAM y enlace Wi-Fi 2.4 GHz:

* **Backend `zero-pip`:** Micro-API en Python 3 estándar (~70 MB RSS con telemetría, Radar IT y Radar de Eventos activos), sin navegadores headless ni dependencias pesadas.
* **Prevención de suspensión:** `sleep.target`, `suspend.target`, `hibernate.target` y `hybrid-sleep.target` enmascarados en systemd; `HandleLidSwitch=ignore` en `/etc/systemd/logind.conf`.
* **Resiliencia de red Wi-Fi:** Watchdog periódico (`net-watchdog`) con recuperación de interfaz `wlp3s0`, reset PCI del adaptador `ath9k` y reconexión automática de Tailscale.
* **Compresión Gzip y caché inmutable:** Nginx comprime el bundle React y sirve assets con hash en caché de 1 año para minimizar tráfico sobre Wi-Fi 2.4 GHz.
