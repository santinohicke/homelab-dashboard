# Arquitectura de Red & Topología del Homelab

Este documento describe el diseño de red, el flujo de tráfico y el modelo de segmentación utilizado en el Homelab (con direcciones IP sanitizadas en rangos de documentación).

---

## 1. Diagrama de Flujo de Datos

```mermaid
flowchart TD
    subgraph WAN ["WAN & Acceso Remoto"]
        Internet["Internet / Clientes Remotos"]
        Tailscale["Tailscale WireGuard Mesh (100.64.0.0/10)"]
    end

    subgraph LAN ["Red Local Residencial (192.168.1.0/24)"]
        Router["Router Gateway (192.168.1.1)"]
        WiFiClients["Dispositivos Domésticos (WiFi)"]
        HostPC["Workstation / Notebook (WiFi)"]
    end

    subgraph Host ["Lenovo Server Headless — Ubuntu 22.04 LTS (192.168.1.100)"]
        UFW["Firewall UFW & Fail2ban"]
        PiHole["Pi-hole FTL DNS (:53 / :8080)"]
        MicroAPI["Micro-API Python stdlib (:8088)"]

        subgraph DockerBridge ["Docker Virtual Bridge (172.20.0.0/16)"]
            NPM["Nginx Proxy Manager (:80 / :443 / :81)"]
            Dashboard["Homelab Dashboard Web (:3000)"]
            Vaultwarden["Vaultwarden Bóveda Cifrada (:8085)"]
            Kuma["Uptime Kuma SLA Monitor (:3001)"]
            Portainer["Portainer CE (:9443)"]
        end

        subgraph HostNet ["Docker Host Network Mode"]
            HA["Home Assistant (:8123)"]
        end
    end

    Internet -->|Ingress Cifrado WireGuard| Tailscale
    Tailscale --> UFW
    WiFiClients -->|DNS Queries :53| PiHole
    HostPC -->|Tráfico LAN HTTP/S :443| NPM
    Router -->|Enlace Wi-Fi wlp3s0| UFW

    UFW --> NPM
    PiHole -->|Resolución Local *.homelab.local| NPM
    NPM -->|Ruteo Interno Proxy| Dashboard
    Dashboard -->|/api/v1/*| MicroAPI
    NPM -->|Ruteo Interno Proxy| Vaultwarden
    NPM -->|Ruteo Interno Proxy| Kuma
    NPM -->|Ruteo Interno Proxy| Portainer
    NPM -->|Ruteo Interno Proxy| HA
```

---

## 2. Segmentación de Red

| Red / Subred | Tipo | Propósito | Rango de IPs (ejemplo) |
| :--- | :--- | :--- | :--- |
| **LAN Primaria** | Wi-Fi 2.4 GHz (`wlp3s0`) | Dispositivos del hogar y servidor físico | `192.168.1.0/24` |
| **Docker Bridge** | Virtual (Bridge) | Aislamiento entre contenedores de infraestructura | `172.20.0.0/16` |
| **Tailscale Mesh** | Overlay (WireGuard, `tailscale0`) | Conexión remota cifrada punto a punto sin abrir puertos WAN | `100.64.0.0/10` |

---

## 3. Resolución de Nombres (DNS Split-Horizon)
* **Localmente:** Pi-hole FTL intercepta consultas DNS para `*.homelab.local` y responde con la IP interna del servidor (`192.168.1.100`).
* **Remotamente:** Tailscale MagicDNS resuelve el host (`homelab.tailnet-example.ts.net`) dentro de la malla WireGuard.
