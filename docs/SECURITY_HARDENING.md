# Guía de Fortalecimiento & Seguridad (Hardening)

Este documento detalla las medidas de seguridad implementadas a nivel de Sistema Operativo, Docker y Red para operar el servidor Lenovo (Ubuntu 22.04 LTS, Wi-Fi `wlp3s0`, Tailscale `tailscale0`) de forma confiable 24/7.

---

## 1. Hardening de Acceso SSH (OpenSSH)
* **Autenticación por Llaves Ed25519:** Autenticación interactiva por contraseña deshabilitada.
* **Acceso Root Deshabilitado:** `PermitRootLogin no`.
* **Configuración de referencia en `/etc/ssh/sshd_config.d/hardening.conf`:**
  ```ini
  Port 22
  PermitRootLogin no
  PasswordAuthentication no
  PubkeyAuthentication yes
  KbdInteractiveAuthentication no
  X11Forwarding no
  MaxAuthTries 3
  ClientAliveInterval 300
  ClientAliveCountMax 2
  ```

---

## 2. Reglas de Firewall (UFW)
Política restrictiva por defecto (denegar entrante, permitir saliente) sobre las interfaces reales `wlp3s0` (LAN Wi-Fi) y `tailscale0` (VPN WireGuard):
```bash
sudo ufw default deny incoming
sudo ufw default allow outgoing

# Acceso SSH únicamente desde LAN Wi-Fi y Tailscale
sudo ufw allow in on wlp3s0 to any port 22 proto tcp
sudo ufw allow in on tailscale0 to any port 22 proto tcp

# Tráfico Web hacia el Reverse Proxy
sudo ufw allow in on wlp3s0 to any port 80 proto tcp
sudo ufw allow in on wlp3s0 to any port 443 proto tcp

# Consultas DNS para Pi-hole
sudo ufw allow in on wlp3s0 to any port 53 proto udp
sudo ufw allow in on wlp3s0 to any port 53 proto tcp

sudo ufw enable
```

---

## 3. Prevención de Ataques de Fuerza Bruta (Fail2ban)
* **Cárcel SSH (`sshd`):** Monitorea `/var/log/auth.log` y bloquea IPs tras múltiples fallos consecutivos de autenticación.
* **Cárcel Web (`npm-badbots`):** Escanea peticiones 400/403/404 repetidas en Nginx Proxy Manager buscando rutas de escaneo automatizado (`.env`, `wp-login`, `xmlrpc`).

---

## 4. Cifrado TLS 1.3 & Contención de Red
* Acceso remoto sin puertos abiertos en WAN: todo el acceso externo viaja por Tailscale WireGuard (`100.64.0.0/10`) con certificado TLS emitido por Let's Encrypt sobre MagicDNS.
* Radar de Eventos aplica guardia anti-SSRF en altas manuales de fuentes: exige `https://`, rechaza IPs literales, loopback, LAN RFC 1918, link-local y Tailscale/CGNAT (`100.64.0.0/10`), validando también cada salto de redirect y respetando `robots.txt`.
* Cifrado Zero-Knowledge en Vaultwarden: las claves de cifrado nunca abandonan el dispositivo cliente.
