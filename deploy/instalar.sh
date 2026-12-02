#!/usr/bin/env bash
# Instala CaucionBot en un servidor Ubuntu/Debian para que corra solo de lunes a viernes.
#
# Uso (como root, en un servidor nuevo):
#   curl -fsSL https://raw.githubusercontent.com/agustonn/CaucionBot/claude/financial-bot-auto-deposits-s0dl6k/deploy/instalar.sh | sudo bash
# o, si ya clonaste el repo:
#   sudo bash /opt/CaucionBot/deploy/instalar.sh
#
# Se puede correr más de una vez: no pisa tu .env ni tu historial.
set -euo pipefail

REPO="${REPO:-https://github.com/agustonn/CaucionBot.git}"
RAMA="claude/financial-bot-auto-deposits-s0dl6k"
DIR="${DIR:-/opt/CaucionBot}"
USUARIO="${USUARIO:-caucionbot}"
SYSTEMD="${SYSTEMD:-/etc/systemd/system}"

if [ "$(id -u)" -ne 0 ]; then
  echo "Corré este script con sudo." >&2
  exit 1
fi

echo "==> Paquetes (python3, git, zona horaria)"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq python3 git tzdata >/dev/null

echo "==> Reloj sincronizado (el bot opera al minuto)"
timedatectl set-ntp true || true

echo "==> Usuario de sistema $USUARIO"
id "$USUARIO" >/dev/null 2>&1 || useradd --system --home-dir "$DIR" --shell /usr/sbin/nologin "$USUARIO"

echo "==> Código en $DIR"
git config --system --add safe.directory "$DIR" 2>/dev/null || true
if [ -d "$DIR/.git" ]; then
  git -C "$DIR" fetch -q origin "$RAMA"
  git -C "$DIR" checkout -q "$RAMA"
  git -C "$DIR" merge -q --ff-only "origin/$RAMA"
else
  git clone -q -b "$RAMA" "$REPO" "$DIR"
fi

if [ ! -f "$DIR/.env" ]; then
  cp "$DIR/.env.example" "$DIR/.env"
  # En el servidor nadie puede confirmar por consola
  sed -i 's/^MODO=.*/MODO=auto/' "$DIR/.env"
  NUEVO_ENV=1
fi
chown -R "$USUARIO:$USUARIO" "$DIR"
chmod 600 "$DIR/.env"

echo "==> Servicio y horario (lunes a viernes 10:58, hora de Buenos Aires)"
sed "s#/opt/CaucionBot#$DIR#; s#^User=.*#User=$USUARIO#" "$DIR/deploy/caucionbot.service" > "$SYSTEMD/caucionbot.service"
cp "$DIR/deploy/caucionbot.timer" "$SYSTEMD/"
systemctl daemon-reload
systemctl enable --now caucionbot.timer >/dev/null

echo
echo "Listo. Próxima corrida:"
systemctl list-timers caucionbot.timer --no-pager | sed -n 2p
echo
if [ "${NUEVO_ENV:-0}" = 1 ]; then
  echo "FALTA: cargá tus claves en $DIR/.env (sudo nano $DIR/.env) y después probá con:"
else
  echo "Tu .env ya existía y no se tocó. Probá con:"
fi
echo "  cd $DIR && sudo -u $USUARIO python3 -m caucionbot.main doctor"
echo "  cd $DIR && sudo -u $USUARIO python3 -m caucionbot.main aviso"
echo "Logs del día:  journalctl -u caucionbot -f"
