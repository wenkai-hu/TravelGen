#!/usr/bin/env bash
# ============================================================
# TravelGen 服务器安全体检（只读脚本：不改任何配置、不重启服务）
# 用法：把本文件传到服务器上执行，或整段贴进阿里云 Workbench 里跑
#   bash server-audit.sh 2>&1 | tee /tmp/travelgen-audit.txt
# 然后把输出贴回给我判读。
# ============================================================
set -u

hr() { echo; echo "===== $* ====="; }

hr "1. 系统与身份"
date -Is; hostname; uname -srm; echo "user: $(whoami)"; id
echo "最近登录："; last -a 2>/dev/null | head -8

hr "2. 监听端口（谁在对外，重点看 0.0.0.0 / ::）"
ss -tlnp 2>/dev/null || netstat -tlnp

hr "3. 内层防火墙（阿里云轻量防火墙之外还有没有别的口子）"
command -v ufw >/dev/null && ufw status verbose
command -v firewall-cmd >/dev/null && firewall-cmd --list-all 2>/dev/null
echo "--- iptables ---"
iptables -S 2>/dev/null | head -40

hr "4. Web 服务（80/443 还在不在 listen）"
systemctl is-active nginx 2>/dev/null || echo "nginx: 非 systemd 或未装"
nginx -v 2>&1
echo "--- 站点配置摘要 ---"
nginx -T 2>/dev/null | grep -nE '^\s*(server_name|listen|root|proxy_pass|auth_basic|allow|deny|location)' | head -80
echo "--- 站点文件 ---"
ls -l /etc/nginx/conf.d/ /etc/nginx/sites-enabled/ 2>/dev/null

hr "5. 应用进程（服务是否还在跑）"
ps -eo pid,user,etime,args | grep -E '[u]vicorn|[p]ython.*main\.py|[n]ginx: master|[n]ode ' | head -20
echo "--- docker（如果有）---"
command -v docker >/dev/null && docker ps --format '{{.Names}} {{.Image}} {{.Ports}}' 2>/dev/null

hr "6. 应用目录与敏感文件权限"
for f in $(find /root /opt /srv /home /www /data -maxdepth 5 -path '*experiments/config.json' 2>/dev/null | head -5); do
  ls -l "$f"; echo "  -> 所属目录: $(dirname "$f")"
done
echo "--- .env / 备份 ---"
find /root /opt /srv /home /www /data -maxdepth 5 \( -name '.env' -o -name 'config.json.bak' -o -name '*.sql' \) 2>/dev/null | head -20
echo "--- 仓库是否在服务器上（含 .git 就有历史泄露风险）---"
find /root /opt /srv /home /www /data -maxdepth 4 -name '.git' -type d 2>/dev/null | head

hr "7. SSH 暴露面"
echo "--- authorized_keys ---"
cat ~/.ssh/authorized_keys 2>/dev/null | sed 's/\(AAAA[A-Za-z0-9+/]\{20\}\)[A-Za-z0-9+/]*/\1.../' | head -10
ls -ld ~/.ssh 2>/dev/null
echo "--- 密码登录是否允许 ---"
grep -E '^\s*(PasswordAuthentication|PermitRootLogin)' /etc/ssh/sshd_config /etc/ssh/sshd_config.d/*.conf 2>/dev/null
echo "--- 近 24h SSH 失败次数 ---"
if [ -f /var/log/auth.log ]; then grep -c 'Failed password' /var/log/auth.log 2>/dev/null; fi
journalctl -u ssh --since -24h --no-pager 2>/dev/null | grep -c 'Failed password'

hr "8. 访问日志：被刷的证据（Top IP / Top 路径）"
for f in /var/log/nginx/*access*.log; do
  [ -f "$f" ] || continue
  echo "--- $f （总行数 $(wc -l < "$f")）"
  echo "Top IP:";  awk '{print $1}' "$f" | sort | uniq -c | sort -rn | head -8
  echo "Top 路径:"; awk '{print $7}' "$f" | sort | uniq -c | sort -rn | head -8
  echo "最近 5 条:"; tail -5 "$f"
done

hr "9. 前端产物里有没有被打包进 key（只报文件名，不打印内容）"
for d in $(find /root /opt /srv /home /www /data -maxdepth 5 -type d -name dist 2>/dev/null | head -5); do
  echo "check $d"
  grep -rlE 'ark-[0-9a-f]{8}-|bce-v3/|sk-[A-Za-z0-9]{20,}' "$d" 2>/dev/null | head
done

hr "10. 定时任务 / 自启（确认没有额外的东西在跑）"
crontab -l 2>/dev/null | head -10
ls -l /etc/cron.d/ 2>/dev/null
systemctl list-units --type=service --state=running --no-pager 2>/dev/null | head -20

hr "11. 数据库（只报监听地址；账号权限请人工查）"
ss -tlnp 2>/dev/null | grep -E ':3306|:6379' || echo "3306/6379 未监听（好）"
echo "人工查（可选，会提示输密码）："
echo "  mysql -uroot -p -e \"select user,host,plugin from mysql.user;\""

hr "12. FastAPI 文档/调试路由是否暴露给本机"
curl -s -o /dev/null -w 'localhost:8000/docs -> HTTP %{http_code}\n' --max-time 5 http://127.0.0.1:8000/docs 2>/dev/null
curl -s -o /dev/null -w 'localhost:8000/api/health -> HTTP %{http_code}\n' --max-time 5 http://127.0.0.1:8000/api/health 2>/dev/null

echo
echo "===== 体检结束 ====="
