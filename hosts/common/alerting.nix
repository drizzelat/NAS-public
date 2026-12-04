# One alert sender per host: nas-notify mails the alert through Amazon SES (SMTP, STARTTLS) with
# the host's own pinned credential in /run/agenix/alert-smtp-netrc; without it, logs at crit.
# Units opt in with onFailure = [ "notify-failure@%n.service" ]. SES setup:
# docs/runbooks/setup-operations/email-setup.md#host-alerts.
{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.nas.alerts;
  smtpHost = "email-smtp.eu-central-1.amazonaws.com";
  # writeShellScriptBin, not writeShellApplication: ShellCheck is not in the offline cache.
  # Accepts `-s subject` (zed, own callers) or a sendmail-style message with a
  # Subject: header on stdin (smartd). Other arguments (recipients, -i) are ignored.
  nasNotify = pkgs.writeShellScriptBin "nas-notify" ''
    set -euo pipefail
    export PATH=${
      lib.makeBinPath [
        pkgs.coreutils
        pkgs.curl
        pkgs.gnugrep
        pkgs.gnused
        pkgs.util-linux
      ]
    }
    subject=""
    while [ $# -gt 0 ]; do
      case "$1" in
        -s) subject="$2"; shift 2 ;;
        *) shift ;;
      esac
    done
    body="$(cat)"
    if [ -z "$subject" ]; then
      subject="$(printf '%s\n' "$body" | grep -m1 '^Subject: ' | sed 's/^Subject: //' || true)"
    fi
    subject="${cfg.name}: ''${subject:-alert}"

    logger -t nas-notify -p daemon.crit -- "$subject"
    netrc=/run/agenix/alert-smtp-netrc
    if [ ! -r "$netrc" ]; then
      echo "nas-notify: $netrc missing, alert only logged" >&2
      exit 1
    fi
    # RFC 2047 for a non-ASCII subject; mail lines must stay under 998 bytes.
    header_subject="$subject"
    if printf '%s' "$subject" | LC_ALL=C grep -q '[^ -~]'; then
      header_subject="=?UTF-8?B?$(printf '%s' "$subject" | base64 -w0)?="
    fi
    {
      printf 'From: %s <%s>\n' "${cfg.name}" "${cfg.from}"
      printf 'To: %s\n' "${cfg.to}"
      printf 'Subject: %s\n' "$header_subject"
      printf 'Date: %s\n' "$(LC_ALL=C date -R)"
      printf 'MIME-Version: 1.0\nContent-Type: text/plain; charset=UTF-8\nContent-Transfer-Encoding: 8bit\n\n'
      printf '%s\n' "''${body:0:20000}" | fold -b -w 900
    } |
      curl -fsS --max-time 30 --retry 3 --ssl-reqd --crlf \
        --url "smtp://${smtpHost}:587" --netrc-file "$netrc" \
        --mail-from "${cfg.from}" --mail-rcpt "${cfg.to}" --upload-file - >/dev/null
  '';
in
{
  options.nas.alerts = {
    name = lib.mkOption {
      type = lib.types.str;
      description = "Sender display name and subject prefix, e.g. NAS.";
    };
    from = lib.mkOption {
      type = lib.types.str;
      description = "From address; the host's SES credential is pinned to exactly this one.";
    };
    to = lib.mkOption {
      type = lib.types.str;
      default = "you@example.com";
      description = "Where alerts go.";
    };
  };

  config = {
    environment.systemPackages = [ nasNotify ];

    systemd.services."notify-failure@" = {
      description = "Alert on failure of %i";
      serviceConfig = {
        Type = "oneshot";
        ExecStart = "${pkgs.writeShellScript "notify-failure" ''
          ${pkgs.systemd}/bin/journalctl -u "$1" -n 40 --no-pager -o cat |
            ${nasNotify}/bin/nas-notify -s "unit failed: $1"
        ''} %i";
      };
    };

    _module.args.nasNotify = nasNotify;
  };
}
