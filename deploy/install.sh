#!/usr/bin/env bash
# Instala o actualiza vertice-content-agent en el VPS (AlmaLinux 9, como root).
# Es idempotente: se puede ejecutar las veces que haga falta.
#
#   git clone https://github.com/miguelmartt/vertice-content-agent.git /root/vertice-content-agent
#   bash /root/vertice-content-agent/deploy/install.sh
#
# No arranca el servicio hasta que /etc/vertice-content-agent/env tenga los tokens.

set -Eeuo pipefail
shopt -s inherit_errexit 2>/dev/null || true

readonly APP="vertice-content-agent"
readonly SERVICE_USER="vca"
SRC_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
readonly SRC_DIR
readonly INSTALL_DIR="/opt/${APP}"
readonly STATE_DIR="/var/lib/${APP}"
readonly CONF_DIR="/etc/${APP}"
readonly ENV_FILE="${CONF_DIR}/env"
readonly UNIT_FILE="/etc/systemd/system/${APP}.service"

info() { printf '==> %s\n' "$*"; }
warn() { printf 'AVISO: %s\n' "$*" >&2; }
die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }
trap 'die "fallo en la línea ${LINENO}"' ERR
cd /  # quien entra como root está en /root, donde el usuario del servicio no puede ni mirar: find se negaría a seguir

[[ ${EUID} -eq 0 ]] || die "ejecútalo como root"
[[ -f "${SRC_DIR}/vca/__main__.py" ]] || die "no encuentro el código en ${SRC_DIR}"
command -v systemctl >/dev/null || die "hace falta systemd"
command -v git >/dev/null || die "falta git (dnf install git)"
command -v python3 >/dev/null || die "falta python3"
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' \
    || die "hace falta Python 3.9 o superior"

if ! id -u "${SERVICE_USER}" >/dev/null 2>&1; then
    info "Creando el usuario de sistema ${SERVICE_USER}"
    useradd --system --home-dir "${STATE_DIR}" --shell /sbin/nologin "${SERVICE_USER}"
fi

info "Copiando el código a ${INSTALL_DIR}"
install -d -o root -g root -m 0755 "${INSTALL_DIR}"
staging="$(mktemp -d "${INSTALL_DIR}/.vca.XXXXXX")"
cp -a "${SRC_DIR}/vca" "${staging}/vca"
chown -R root:root "${staging}"
chmod -R u=rwX,go=rX "${staging}"
if [[ -d "${INSTALL_DIR}/vca" ]]; then
    mv "${INSTALL_DIR}/vca" "${staging}/vca.old"
fi
mv "${staging}/vca" "${INSTALL_DIR}/vca"
rm -r --one-file-system -- "${staging}"

install -d -o "${SERVICE_USER}" -g "${SERVICE_USER}" -m 0750 "${STATE_DIR}"
# La 0.2.0 creaba la base de datos legible por otros usuarios (dentro de una carpeta cerrada). Lo cambia el
# propio usuario del servicio: root no toca archivos de una carpeta en la que escribe otro.
runuser -u "${SERVICE_USER}" -- find "${STATE_DIR}" -maxdepth 1 -type f -name 'vca.sqlite3*' -exec chmod 0600 {} +
install -d -o root -g "${SERVICE_USER}" -m 0750 "${CONF_DIR}"
if [[ ! -f "${ENV_FILE}" ]]; then
    install -o root -g "${SERVICE_USER}" -m 0640 "${SRC_DIR}/.env.example" "${ENV_FILE}"
    info "Creado ${ENV_FILE}: rellénalo antes de arrancar"
fi
# Los tokens: los lee root (systemd) y el grupo del servicio; nadie más.
chown root:"${SERVICE_USER}" "${ENV_FILE}"
chmod 0640 "${ENV_FILE}"

install -o root -g root -m 0644 "${SRC_DIR}/deploy/${APP}.service" "${UNIT_FILE}"
systemctl daemon-reload
systemctl enable "${APP}" >/dev/null

# Atajo para la línea de órdenes: `vca status`, `vca research`… como el usuario del servicio.
# La configuración la lee Python como datos (--env-file), igual que systemd: no pasa por un shell.
cat > /usr/local/bin/vca <<EOF
#!/usr/bin/env bash
umask 077
cd ${INSTALL_DIR} || exit 1
exec runuser -u ${SERVICE_USER} -- env -i HOME=${STATE_DIR} VCA_STATE_DIR=${STATE_DIR} DISABLE_AUTOUPDATER=1 \\
    PYTHONPATH=${INSTALL_DIR} PATH=${STATE_DIR}/.local/bin:/usr/local/bin:/usr/bin:/bin \\
    python3 -m vca --env-file ${ENV_FILE} "\$@"
EOF
chmod 0755 /usr/local/bin/vca

# Comprobaciones de lo que no instala este script.
setting() { sed -n "s/^$1=//p" "${ENV_FILE}" | tail -n1; }
site_type="$(setting VCA_SITE_TYPE)"
if [[ "${site_type:-laravel}" == "laravel" ]]; then
    php_bin="$(setting VCA_PHP_BIN)"
    command -v "${php_bin:-php}" >/dev/null || warn "no encuentro PHP (${php_bin:-php}): ponlo en VCA_PHP_BIN (por ejemplo, php83)"
fi
claude_bin="${STATE_DIR}/.local/bin/claude"
if [[ ! -x "${claude_bin}" ]]; then
    warn "Claude Code no está instalado para ${SERVICE_USER}. Instálalo con:"
    warn "  runuser -u ${SERVICE_USER} -- env HOME=${STATE_DIR} bash -c 'curl -fsSL https://claude.ai/install.sh | bash'"
fi

if grep -qE '^VCA_TELEGRAM_TOKEN=.+' "${ENV_FILE}" && grep -qE '^CLAUDE_CODE_OAUTH_TOKEN=.+' "${ENV_FILE}"; then
    info "Comprobando la configuración"
    if /usr/local/bin/vca check; then
        systemctl restart "${APP}"
        info "Servicio en marcha: journalctl -u ${APP} -f"
    else
        warn "La comprobación ha fallado: corrige ${ENV_FILE} y vuelve a ejecutar este script"
    fi
else
    info "Servicio habilitado pero parado: rellena ${ENV_FILE} y vuelve a ejecutar este script"
fi
