#!/usr/bin/env bash
# Run against a disposable source checkout, as a non-root operator.
# This exercises only source and synthetic fixtures. No live system changes.
set -Eeuo pipefail
[[ $(id -u) != 0 ]] || { echo 'STOP: qualification must run unprivileged'; exit 2; }
cd "$(dirname "$0")/../.."
command -v php >/dev/null || { echo 'STOP: PHP CLI not present'; exit 2; }
command -v node >/dev/null || { echo 'STOP: Node syntax checker not present'; exit 2; }
php -r 'foreach (["pdo_sqlite","sodium"] as $ext) if (!extension_loaded($ext)) {fwrite(STDERR,"STOP: missing PHP ".$ext."\n");exit(2);}'
for file in CMS/app/remote_releases.php CMS/app/source_releases.php CMS/node-release.php CMS/tests/remote_release_test.php; do
    php -l "$file"
done
# These explicitly synthetic release fixtures must run in the disposable checkout,
# never against a live CMS private directory.
for file in CMS/tests/remote_release_test.php CMS/tests/source_release_test.php CMS/tests/source_deploy_test.php CMS/tests/release_schema_migration_test.php; do
    [[ -f "$file" ]] || { echo "STOP: expected fixture missing: $file"; exit 2; }
    php "$file"
done
python3 -B -m unittest discover -s deploy/release/tests -v
python3 -B -m unittest discover -s realtime/tests -v
node --check CMS/assets/live.js
bash deploy/release/install-ubuntu.sh --check
bash deploy/release/install-remote-gentoo.sh --check
bash deploy/release/enroll-gentoo-ubuntu.sh --check
bash deploy/release/install-remote-org.sh --check
bash deploy/release/enroll-org-ubuntu.sh --check
echo 'PASS isolated source qualification; native enrollment and actual deployment remain separate.'
