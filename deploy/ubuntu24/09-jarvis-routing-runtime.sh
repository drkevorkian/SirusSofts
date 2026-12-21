#!/bin/bash
# Exact source-only release retrieval; runs guarded native preflight then apply.
set -Eeuo pipefail
umask 077
[ "$(id -u)" = 0 ] || { echo 'STOP: Ubuntu production VPS root required'; exit 1; }
. /etc/os-release
[ "$ID" = ubuntu ] || { echo 'STOP: Ubuntu production VPS required'; exit 1; }
src=https://raw.githubusercontent.com/drkevorkian/SirusSofts/5acbfd0d796054a93e0dca7b7f4565243034a2a6
d=$(mktemp -d)
cd "$d"
cat > SOURCE-MANIFEST.sha256 <<'MANIFEST_CMS'
4ebe7a3b270c4d1405acbd638e9e6a3828938afc9fbec226e8f49fc5707ede7f  CMS/app/access.php
a9f3260ce0005a448739621b8a41fa5fd5ac94ad775b76f92b726f7ac873a111  CMS/app/ai_api.php
c74b8e4e71d7c3629d9d2fbe07567798ddec6764ccb2b168d3f2e233d094f0a9  CMS/app/ai_chat_files.php
29d7c326c674c4a5b3d9c947db1a3b118ae463eb46692bd5d184eb6c16826e91  CMS/app/ai_continuous.php
bd978f0645db751c25c162ef668674369a1eeef06bb81ee05138b655e85a579c  CMS/app/ai_gentoo.php
384f4b8cf4873faa559324cbcc637000a292b74aac370543cfb35ba86bb67403  CMS/app/ai_imports.php
3b7426e66b5a14cf5c3683b59c4423794739f95fcee5e612f4d205cc8ee6abf9  CMS/app/ai_manual_view.php
8ffa9b3415910c7230d7c5d9f53d7f68b8def461732afbfdc46a7f3a30cf77b9  CMS/app/ai_pdf_pipeline.php
51ac3c27f8518fe706e7b569e0d5d1bde1260fd1669569946e1a0d071889d221  CMS/app/ai_procedures.php
bedd4d24b6fa25a351c94c8856cb39d16517601c77683935aaaa50f82abd4ab4  CMS/app/ai_research.php
fe65cbc13633c7d10e5bbe0649cc11e76db5a0c5f42db78ff11e32ac7974252f  CMS/app/ai_titles.php
94d370bf9cbd213bd37a8e51eca5f5d09554a87ca32d280841528793e9fad10f  CMS/app/ai_training.php
3ce4d51fddb9d384a6c76eb649129cd8563f67a909f76e48d08003e6df9938ac  CMS/app/ai_workspace.php
be8490351d65a46d52c5d1c70b6f79dd928e647d0963bcdda882c8693bf235ea  CMS/app/core.php
f899de50936831953a6dc373162a17d261275222a5526600cdc6eb6b74899d0c  CMS/tests/ai_google_route_test.php
MANIFEST_CMS
cat > WEB-MANIFEST.sha256 <<'MANIFEST_WEB'
a7e187db527fa79519ec5d732db28d8fd0aeadbdddd6d300db8351662e418f0e  web/index.html
4ef01eeec1f2e4a9505368fd22126eedcf69be77687784cc149d422af92c93b9  web/app.js
MANIFEST_WEB
while read -r checksum path; do
    mkdir -p "$(dirname "$path")"
    curl -fsS --max-time 25 "$src/$path" -o "$path"
    printf '%s  %s\n' "$checksum" "$path" | sha256sum -c -
done < SOURCE-MANIFEST.sha256
while read -r checksum path; do
    mkdir -p "$(dirname "$path")"
    curl -fsS --max-time 25 "$src/sirus-ai-dual-tunnel/ubuntu/$path" -o "$path"
    printf '%s  %s\n' "$checksum" "$path" | sha256sum -c -
done < WEB-MANIFEST.sha256
cat > install-cms-google-route.sh <<'CMS_INSTALLER'
#!/bin/bash
set -Eeuo pipefail
umask 077
die(){ echo "STOP: $*" >&2; exit 1; }
cd -- "$(dirname -- "$0")"
sha256sum -c --quiet SOURCE-MANIFEST.sha256 || die 'package hash mismatch'
target="${1:-}"
if [[ -z "$target" ]]; then
    shopt -s nullglob
    paths=(/home/*/web/sirussofts.com/public_html/app/ai_api.php /var/www/vhosts/sirussofts.com/httpdocs/app/ai_api.php)
    [[ ${#paths[@]} -eq 1 ]] || die 'identify exact SirusSofts CMS app/ai_api.php; pass its absolute path'
    target="${paths[0]}"
fi
[[ "$target" = /*/app/ai_api.php && -f "$target" && ! -L "$target" && "$(realpath "$target")" = "$target" ]] || die 'unexpected active CMS source path'
pre=5742b37754f6438de0cf9654e6da47d2bcba30161ab89634bb857f87989fafea
candidate=a9f3260ce0005a448739621b8a41fa5fd5ac94ad775b76f92b726f7ac873a111
actual=$(sha256sum "$target" | cut -d' ' -f1)
[[ "$actual" = "$pre" ]] || die "installed PHP preimage differs ($actual); no files modified"
php=$(command -v php || :)
if [[ -z "$php" ]]; then
    for binary in /usr/bin/php8.4 /usr/bin/php8.3; do
        if [[ -x "$binary" ]]; then php="$binary"; break; fi
    done
fi
[[ -n "$php" ]] || die 'PHP CLI not available'
ext=$("$php" -n -r 'echo ini_get("extension_dir");')
[[ "$ext" = /* && -d "$ext" ]] || die 'PHP extension directory unknown'
args=(-n -d memory_limit=128M -d allow_url_fopen=0 -d 'disable_functions=curl_exec,curl_multi_exec,fsockopen,pfsockopen,stream_socket_client,stream_socket_server,socket_connect,exec,shell_exec,system,passthru,proc_open,popen')
if ! "$php" "${args[@]}" -r 'exit(class_exists("PDO")?0:1);'; then
    [[ -r "$ext/pdo.so" ]] || die 'PDO unavailable'
    args+=(-d "extension=$ext/pdo.so")
fi
if ! "$php" "${args[@]}" -r 'exit(class_exists("PDO")&&in_array("sqlite",PDO::getAvailableDrivers(),true)?0:1);'; then
    [[ -r "$ext/pdo_sqlite.so" ]] || die 'PDO SQLite unavailable'
    args+=(-d "extension=$ext/pdo_sqlite.so")
fi
sandbox=$(mktemp -d)
cleanup(){ rm -rf -- "$sandbox"; }
trap cleanup EXIT
mkdir "$sandbox/private"
export SIRUS_CMS_PRIVATE_ROOT="$sandbox/private"
for f in CMS/app/*.php CMS/tests/*.php; do "$php" "${args[@]}" -l "$f" >/dev/null; done
"$php" "${args[@]}" CMS/tests/ai_google_route_test.php || die 'isolated fixture failed; no deployment'
echo 'PASS: PHP source lint and isolated CMS route/runtime metadata acceptance'
if [[ "${APPLY:-0}" != 1 ]]; then
    echo "PASS: read-only preflight; target: $target; set APPLY=1 to install the exact tested file."
    exit 0
fi
[[ "$EUID" = 0 ]] || die 'root required for installation'
[[ "$(sha256sum "$target" | cut -d' ' -f1)" = "$pre" ]] || die 'active source changed during test'
backup=$(mktemp -d /root/jarvis-google-cms-backup.XXXXXX)
cp -a -- "$target" "$backup/ai_api.php"
tmp=$(mktemp "$(dirname "$target")/.ai_api.XXXXXX")
trap 'rm -f -- "$tmp"; cleanup' EXIT
cp -a -- "$target" "$tmp"
cat CMS/app/ai_api.php > "$tmp"
[[ "$(sha256sum "$tmp" | cut -d' ' -f1)" = "$candidate" ]] || die 'staging hash mismatch'
[[ "$(sha256sum "$target" | cut -d' ' -f1)" = "$pre" ]] || die 'active source changed before atomic replacement'
mv -fT -- "$tmp" "$target"
[[ "$(sha256sum "$target" | cut -d' ' -f1)" = "$candidate" ]] || die "readback mismatch; reviewed backup: $backup"
echo "PASS: explicit Google CMS route installed; no service restart or data transfer; backup: $backup"
CMS_INSTALLER
cat > install-vps-route-ui.sh <<'UI_INSTALLER'
#!/bin/bash
set -Eeuo pipefail
umask 077
stop(){ echo "STOP: $*" >&2; exit 1; }
[ "$(id -u)" = 0 ] || stop 'Ubuntu production VPS root required'
. /etc/os-release
[ "$ID" = ubuntu ] || stop 'Ubuntu production VPS required'
cd "$(dirname "$0")"
sha256sum -c WEB-MANIFEST.sha256
cms=/home/sirusweb/web/sirussofts.com/public_html/app/ai_api.php
web=/opt/sirus-ai-dual/ubuntu/web
[ -d "$web" ] && [ "$(realpath "$web")" = "$web" ] || stop 'Unexpected AI gateway frontend directory'
for f in "$cms" "$web/index.html" "$web/app.js"; do
  [ -f "$f" ] && [ ! -L "$f" ] && [ "$(realpath "$f")" = "$f" ] || stop "Unexpected live file $f"
done
pre_index=f1e35f114db177e60a77cb711cddbf5ea7cf24676d36642936947ca8a65aa21f
pre_app=7e3dcfa05cc6b612c2485a037c707ef992acd838967165bf95f002cc87f28b01
new_index=a7e187db527fa79519ec5d732db28d8fd0aeadbdddd6d300db8351662e418f0e
new_app=4ef01eeec1f2e4a9505368fd22126eedcf69be77687784cc149d422af92c93b9
check_pre(){
 [ "$(sha256sum "$web/index.html" | cut -d' ' -f1)" = "$pre_index" ] || stop "Live index differs: $(sha256sum "$web/index.html" | cut -d' ' -f1)"
 [ "$(sha256sum "$web/app.js" | cut -d' ' -f1)" = "$pre_app" ] || stop "Live app differs: $(sha256sum "$web/app.js" | cut -d' ' -f1)"
}
check_pre
# Isolated PHP test with no network/exec and exact active PHP preimage.
bash install-cms-google-route.sh "$cms"
backup=$(mktemp -d /root/jarvis-cms-ui-backup.XXXXXX)
cp -a "$cms" "$backup/ai_api.php"
cp -a "$web/index.html" "$web/app.js" "$backup/"
changed=0
rollback(){
 rc=$?
 if [ "$changed" = 1 ]; then
   set +e
   cp -a "$backup/ai_api.php" "$cms"
   cp -a "$backup/index.html" "$web/index.html"
   cp -a "$backup/app.js" "$web/app.js"
   echo "STOP: restored previous website files; backup: $backup"
 fi
 exit "$rc"
}
trap rollback EXIT
check_pre
changed=1
APPLY=1 bash install-cms-google-route.sh "$cms"
stage(){
 f="$1"
 t=$(mktemp "$web/.$f.XXXXXX")
 cp -a "$web/$f" "$t"
 cat "web/$f" > "$t"
 mv -fT "$t" "$web/$f"
}
stage app.js
stage index.html
[ "$(sha256sum "$web/index.html" | cut -d' ' -f1)" = "$new_index" ] || stop 'Index installation hash mismatch'
[ "$(sha256sum "$web/app.js" | cut -d' ' -f1)" = "$new_app" ] || stop 'App installation hash mismatch'
changed=0
echo "PASS: website Google routing and detected runtime labels installed; no services or tunnels restarted. Backup: $backup"
UI_INSTALLER
bash install-vps-route-ui.sh
