# Triển khai Mạng Nội Bộ (LAN / Air-Gapped Docker) & Kiến trúc TCP/IP

Tài liệu này hướng dẫn triển khai **DevAgent Studio (`Team-Agents`)** trên mạng nội bộ doanh nghiệp (LAN) cách ly hoàn toàn Internet và tổng hợp thiết kế mạng TCP/IP áp dụng trong hệ thống.

---

## Phần A — Kiến trúc Mạng Nội Bộ LAN & Docker Cô Lập Không Internet (`internal: true`)

### 1. Sơ đồ Topology
```mermaid
flowchart LR
    subgraph LAN["Mạng Nội Bộ Công Ty (192.168.1.0/24)"]
        U1["Máy đồng nghiệp A (192.168.1.12)"]
        U2["Máy đồng nghiệp B (192.168.1.25)"]
    end

    subgraph HOST["Máy Chủ Nội Bộ (LAN_HOST_IP, ví dụ 192.168.1.50)"]
        subgraph EDGE["Docker Network: lan_edge (bridge)"]
            NGX["nginx-proxy (:8080 -> :80)<br/>RFC 1918 IP Allowlist + WS Upgrade + Timeout 240s"]
        end

        subgraph AIRGAP["Docker Network: ai_airgap (internal: true — KHÔNG CÓ INTERNET)"]
            APP["team-ai-studio (:8899)<br/>ALLOWED_HOSTS + ALLOWED_ORIGINS + offline_mode=True"]
            OLL["ollama-offline (:11434)<br/>qwen2.5:3b + nomic-embed-text"]
        end
    end

    U1 -->|"HTTP/WS :8080"| NGX
    U2 -->|"HTTP/WS :8080"| NGX
    NGX -->|"Reverse Proxy nội bộ"| APP
    APP -->|"HTTP nội bộ (0 Internet)"| OLL
```

### 2. Các bước triển khai LAN thực tế
1. **Lấy địa chỉ IP LAN của máy chủ Windows:**
   ```powershell
   Get-NetIPAddress -AddressFamily IPv4 | Where-Object { $_.IPAddress -notlike "127.*" -and $_.IPAddress -notlike "169.254.*" }
   ```
2. **Nạp sẵn model vào `./ollama-data` (làm 1 lần lúc có mạng, hoặc copy từ `~/.ollama` trên máy host):**
   - Với chế độ chạy hoàn toàn không Internet, copy thư mục models của Ollama vào `./ollama-data` rồi mới bật stack air-gap.
3. **Khởi chạy stack LAN + Air-Gap:**
   ```powershell
   $env:LAN_HOST_IP = "192.168.1.50"
   $env:LAN_PORT = "8080"
   docker compose -f docker-compose.lan.yml up -d --build
   ```
4. **Mở duy nhất cổng `8080` trên Windows Firewall cho Profile Private (LAN):**
   ```powershell
   New-NetFirewallRule -DisplayName "Team-Agents LAN Proxy 8080" -Direction Inbound -Protocol TCP -LocalPort 8080 -Profile Private -Action Allow
   ```
5. **Kiểm chứng cô lập mạng (Proof of Air-Gap):**
   ```powershell
   # 1) Từ container team-ai-studio: gọi Ollama nội bộ phải THÀNH CÔNG
   docker exec team-ai-studio-airgap curl -sf http://ollama-offline:11434/api/tags

   # 2) Từ container team-ai-studio: gọi ra Internet phải THẤT BẠI (Network is unreachable)
   docker exec team-ai-studio-airgap curl -m 3 https://1.1.1.1
   ```

---

## Phần B — Ánh Xạ Mô Hình TCP/IP & Ghi Chú Bảo Mật Mạng

| Tầng TCP/IP | Giao thức tiêu biểu | Ứng dụng thực tế trong DevAgent Studio LAN |
| :--- | :--- | :--- |
| **4. Application** | HTTP/1.1, WebSocket, DNS | FastAPI REST API (`/api/*`), WebSocket (`/ws/events`, `/ws/terminal`), Nginx Reverse Proxy, kiểm tra `Host` / `Origin` / `Sec-Fetch-Site`. |
| **3. Transport** | TCP (3-way handshake), UDP | Cổng `8080` (Nginx), `8899` (FastAPI), `11434` (Ollama). Split Timeout (`connect=10s`, `read=180s/240s`). |
| **2. Internet** | IPv4/IPv6, ICMP, NAT, Routing | Dải IP Private RFC 1918 (`192.168.x.x`, `10.x.x.x`, `172.16-31.x.x`), Loopback (`127.0.0.1`), Docker `internal: true` (xóa default route ra ngoài). |
| **1. Network Access** | Ethernet, Wi-Fi, ARP | Switch/Router nội bộ văn phòng chuyển frame giữa máy trạm và máy chủ chạy Docker. |

### Thiết kế bảo mật mạng cốt lõi
- **Loopback vs Reverse Proxy:** Khi chạy cá nhân (`docker-compose.yml`), backend bind duy nhất `127.0.0.1:8899`. Khi chia sẻ trong LAN (`docker-compose.lan.yml`), backend và Ollama nằm hoàn toàn trong mạng Docker `internal: true`; chỉ **Nginx Reverse Proxy** lắng nghe cổng LAN kèm IP allowlist RFC 1918 và chặn `/ws/terminal` mặc định.
- **WebSocket Upgrade qua Nginx:** Bắt buộc `proxy_http_version 1.1`, `Upgrade $http_upgrade`, `Connection $connection_upgrade` (`HTTP 101 Switching Protocols`) cùng `proxy_read_timeout 3600s`.
- **Phòng thủ 2 chiều (SSRF & DNS Rebinding vs Offline Egress):** `backend/security.py` kiểm tra allowlist `Host` (chặn DNS Rebinding bằng `HTTP 403`), `backend/code_tools.py` chặn SSRF tới metadata/private IP, còn `offline_mode=True` chặn toàn bộ kết nối ra Internet từ LLM/RAG/HTTP/Media.
