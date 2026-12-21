#!/bin/bash
set -Eeuo pipefail
umask 077
stop(){ echo "STOP: $*" >&2; exit 1; }
[ "$(id -u)" -eq 0 ] || stop 'production VPS root required'
. /etc/os-release
[ "$ID" = ubuntu ] || stop 'Ubuntu required'
ref="${1:-}"
[[ "$ref" =~ ^[0-9a-f]{40}$ ]] || stop 'exact reviewed commit required'
live=/opt/sirus-ai-dual/ubuntu/web
[ -d "$live" ] && [ "$(realpath "$live")" = "$live" ] || stop 'unexpected AI frontend path'
for f in app.js index.html; do
    [ -f "$live/$f" ] && [ ! -L "$live/$f" ] || stop "unexpected $f"
done
pre_app=4ef01eeec1f2e4a9505368fd22126eedcf69be77687784cc149d422af92c93b9
pre_index=a7e187db527fa79519ec5d732db28d8fd0aeadbdddd6d300db8351662e418f0e
new_app=39673411ef167a06d26f3c15c89704c75b4f6a57a68f90f04ad7e6d9e434b5f0
new_index=a28b2cba87883999271f421ec71038dcbc77c656ca4637e953b4894ad621e666
hashfile(){ sha256sum "$1" | cut -d' ' -f1; }
if [ "$(hashfile "$live/app.js")" = "$new_app" ] && [ "$(hashfile "$live/index.html")" = "$new_index" ]; then
  echo 'PASS: clickable links already installed'; exit 0
fi
check_pre(){
 [ "$(hashfile "$live/app.js")" = "$pre_app" ] || stop "app.js preimage differs: $(hashfile "$live/app.js")"
 [ "$(hashfile "$live/index.html")" = "$pre_index" ] || stop "index.html preimage differs: $(hashfile "$live/index.html")"
}
check_pre
d=$(mktemp -d)
src="https://raw.githubusercontent.com/drkevorkian/SirusSofts/$ref/sirus-ai-dual-tunnel/ubuntu/web"
for f in app.js index.html; do curl -fsS --max-time 25 "$src/$f" -o "$d/$f"; done
printf '%s  %s\n' "$new_app" "$d/app.js" "$new_index" "$d/index.html" | sha256sum -c -
check_pre
backup=$(mktemp -d /root/jarvis-clickable-links-backup.XXXXXX)
cp -a "$live/app.js" "$live/index.html" "$backup/"
changed=0
rollback(){
 rc=$?
 if [ "$changed" = 1 ]; then
   set +e
   cp -a "$backup/app.js" "$backup/index.html" "$live/"
   echo "STOP: restored original frontend; backup: $backup"
 fi
 exit "$rc"
}
trap rollback EXIT
changed=1
for f in app.js index.html; do
    t=$(mktemp "$live/.$f.XXXXXX")
    cp -a "$live/$f" "$t"
    cat "$d/$f" > "$t"
    mv -fT "$t" "$live/$f"
done
[ "$(hashfile "$live/app.js")" = "$new_app" ] && [ "$(hashfile "$live/index.html")" = "$new_index" ] || stop 'installed hash mismatch'
changed=0
echo "PASS: clickable source links installed. No service or PHP changes. Backup: $backup"
