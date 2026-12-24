<?php
declare(strict_types=1);
if(!defined('SIRUS_CMS_BOOTSTRAPPED')){http_response_code(404);exit;}

/**
 * Remote source release transport is deliberately separate from the generic
 * worker queue: no automatic lease replay and no executable request payload.
 * Host enrollment keys identify scoped request channels, not root authority.
 */
function cms_remote_components(): array {
    return [
        'gentoo-home'=>[
            'gentoo-node/client.py'=>'Gen Two node agent',
            'gentoo-node/dashboard.py'=>'Gen Two node dashboard',
            'JARVIS:runtime'=>'Jarvis runtime dependency group',
        ],
        'ubuntu-org'=>['ORG:security-packages'=>'Honeypot Ubuntu security packages'],
    ];
}
function cms_remote_schema(PDO $db): void {
    $db->exec("CREATE TABLE IF NOT EXISTS cms_remote_release_inventory (
        host TEXT NOT NULL, component TEXT NOT NULL, commit_sha TEXT NOT NULL,
        target_sha256 TEXT NOT NULL, baseline_sha256 TEXT NOT NULL,
        checked_at INTEGER NOT NULL, PRIMARY KEY(host,component)
    )");
    $db->exec("CREATE TABLE IF NOT EXISTS cms_remote_release_plans (
        id TEXT PRIMARY KEY,host TEXT NOT NULL,source_path TEXT NOT NULL,
        commit_sha TEXT NOT NULL,target_sha256 TEXT NOT NULL,baseline_sha256 TEXT NOT NULL,
        state TEXT NOT NULL CHECK(state IN ('planned','approved','canceled')),
        created_by INTEGER NOT NULL,created_at INTEGER NOT NULL,approved_at INTEGER NOT NULL DEFAULT 0
    )");
    $db->exec("CREATE TABLE IF NOT EXISTS cms_remote_release_requests (
        id TEXT PRIMARY KEY, plan_id TEXT NOT NULL, host TEXT NOT NULL,
        action TEXT NOT NULL CHECK(action IN ('apply','rollback')),
        state TEXT NOT NULL CHECK(state IN ('queued','delivered','done','failed','interrupted')),
        body_json TEXT NOT NULL,created_at INTEGER NOT NULL,updated_at INTEGER NOT NULL,
        expires_at INTEGER NOT NULL,result_json TEXT NOT NULL DEFAULT '{}',error TEXT NOT NULL DEFAULT '',
        UNIQUE(host,plan_id,action)
    )");
    $db->exec("CREATE TABLE IF NOT EXISTS cms_org_package_inventory (
        host TEXT PRIMARY KEY CHECK(host='ubuntu-org'),commit_sha TEXT NOT NULL,
        target_sha256 TEXT NOT NULL,baseline_sha256 TEXT NOT NULL,packages_json TEXT NOT NULL
    )");
    $db->exec("CREATE TABLE IF NOT EXISTS cms_org_package_plans (
        plan_id TEXT PRIMARY KEY,packages_json TEXT NOT NULL
    )");
    $db->exec("CREATE TABLE IF NOT EXISTS cms_remote_release_nonces (
        host TEXT NOT NULL,nonce TEXT NOT NULL,seen_at INTEGER NOT NULL,PRIMARY KEY(host,nonce)
    )");
}
function cms_remote_hex(mixed $v,int $length): bool {
    return is_string($v) && (bool)preg_match('/^[a-f0-9]{'.$length.'}$/D',$v);
}
function cms_remote_canonical(array $v): string {
    ksort($v,SORT_STRING);
    return json_encode($v,JSON_UNESCAPED_SLASHES|JSON_THROW_ON_ERROR);
}
function cms_org_package_preview(array $g,callable $resolveReceiptKey): string {
    if(count($g)!==6||array_diff(array_keys($g),['component','commit','target_sha256','baseline_sha256','packages','inventory_signature'])||
       ($g['component']??null)!=='ORG:security-packages'||
       !cms_remote_hex($g['inventory_signature']??null,128))
        throw new InvalidArgumentException('Invalid root package inventory.');
    $sig=$g['inventory_signature'];unset($g['inventory_signature']);
    $public=$resolveReceiptKey('ubuntu-org');
    if(!is_string($public)||strlen($public)!==32||!function_exists('sodium_crypto_sign_verify_detached')||
       !sodium_crypto_sign_verify_detached(hex2bin($sig),cms_remote_canonical($g),$public))
        throw new InvalidArgumentException('Root package inventory signature failed.');
    $rows=$g['packages'];
    if(!is_array($rows)||!array_is_list($rows)||count($rows)>32)
        throw new InvalidArgumentException('Invalid package plan length.');
    $old=[];$new=[];$last='';
    foreach($rows as $r){
        if(!is_array($r)||!array_is_list($r)||count($r)!==3||
           !is_string($r[0])||!preg_match('/^[a-z0-9][a-z0-9+.-]{0,99}(?::[a-z0-9-]{1,24})?$/D',$r[0])||
           !is_string($r[1])||!preg_match('/^[0-9A-Za-z.+:~\-]{1,100}$/D',$r[1])||
           !is_string($r[2])||!preg_match('/^[0-9A-Za-z.+:~\-]{1,100}$/D',$r[2])||
           $r[1]===$r[2]||strcmp($last,$r[0])>=0)throw new InvalidArgumentException('Invalid sorted package identities.');
        $old[]=[$r[0],$r[1]];$new[]=[$r[0],$r[2]];$last=$r[0];
    }
    if(!hash_equals($g['baseline_sha256'],hash('sha256',json_encode($old,JSON_THROW_ON_ERROR)))||
       !hash_equals($g['target_sha256'],hash('sha256',json_encode($new,JSON_THROW_ON_ERROR))))
        throw new InvalidArgumentException('Package preview fingerprint differs.');
    $data=json_encode($rows,JSON_THROW_ON_ERROR);
    if(strlen($data)>6500)throw new InvalidArgumentException('Package preview too large.');
    return $data;
}
function cms_remote_enrollment_file(string $host,string $suffix): ?string {
    if(!isset(cms_remote_components()[$host])||!in_array($suffix,['.channel.key','.receipt.pub'],true))return null;
    $dir='/etc/sirus-release-enrollment';
    $p=$dir.'/'.$host.$suffix;
    if(is_link($dir)||!is_dir($dir)||fileowner($dir)!==0||((fileperms($dir)&0022)!==0)||
       is_link($p)||!is_file($p)||fileowner($p)!==0||filesize($p)!==32||
       ((fileperms($p)&0037)!==0)||!is_readable($p))return null;
    return $p;
}
function cms_remote_enrolled(string $host): bool {
    return cms_remote_enrollment_file($host,'.channel.key')!==null&&
           cms_remote_enrollment_file($host,'.receipt.pub')!==null;
}
function cms_remote_key(string $host): string {
    $p=cms_remote_enrollment_file($host,'.channel.key');
    return $p===null?'':(string)file_get_contents($p);
}
function cms_remote_receipt_key(string $host): string {
    $p=cms_remote_enrollment_file($host,'.receipt.pub');
    return $p===null?'':(string)file_get_contents($p);
}
function cms_remote_inventory(PDO $db,string $host,string $component,?int $now=null): ?array {
    $now??=time();cms_remote_schema($db);
    if(!cms_remote_enrolled($host)||!isset(cms_remote_components()[$host][$component]))return null;
    $q=$db->prepare("SELECT * FROM cms_remote_release_inventory
                    WHERE host=? AND component=? AND checked_at BETWEEN ? AND ?");
    $q->execute([$host,$component,$now-180,$now+5]);
    $row=$q->fetch(PDO::FETCH_ASSOC);
    if($row&&$host==='ubuntu-org'){
        $p=$db->prepare('SELECT packages_json FROM cms_org_package_inventory WHERE host=? AND commit_sha=? AND target_sha256=? AND baseline_sha256=?');
        $p->execute([$host,$row['commit_sha'],$row['target_sha256'],$row['baseline_sha256']]);
        $packages=$p->fetchColumn();
        if(!is_string($packages))return null;
        $row['packages_json']=$packages;
    }
    return $row?:null;
}
function cms_remote_request(PDO $db,string $body,string $signature,callable $resolveKey,?int $now=null,?callable $resolveReceiptKey=null): array {
    $now??=time();
    if(strlen($body)>8192 || !cms_remote_hex($signature,64))
        throw new InvalidArgumentException('Invalid release transport envelope.');
    $m=json_decode($body,true,12,JSON_THROW_ON_ERROR);
    if(!is_array($m)||array_is_list($m)||
       !is_string($m['host']??null)||!isset(cms_remote_components()[$m['host']])||
       !is_int($m['sent_at']??null)||abs($now-$m['sent_at'])>120||
       !cms_remote_hex($m['nonce']??null,32)||
       !in_array($m['op']??null,['inventory','claim','receipt'],true))
        throw new InvalidArgumentException('Invalid enrolled release channel.');
    $host=$m['host'];$key=$resolveKey($host);
    if(!is_string($key)||strlen($key)!==32||
       !hash_equals(hash_hmac('sha256',$body,$key),$signature))
        throw new RuntimeException('Remote release channel authentication failed.');
    $op=$m['op'];
    $allowed=['host','sent_at','nonce','op'];
    if($op==='inventory')$allowed[]='groups';
    if($op==='receipt'){$allowed[]='receipt';$allowed[]='receipt_signature';}
    if(count($m)!==count($allowed)||array_diff(array_keys($m),$allowed))
        throw new InvalidArgumentException('Unexpected release transport field.');
    cms_remote_schema($db);
    $db->beginTransaction();
    try{
        $db->prepare('DELETE FROM cms_remote_release_nonces WHERE seen_at<?')->execute([$now-86400]);
        $db->prepare('INSERT INTO cms_remote_release_nonces VALUES(?,?,?)')->execute([$host,$m['nonce'],$now]);
        if($op==='inventory'){
            $groups=$m['groups']??null;
            if(!is_array($groups)||!array_is_list($groups)||count($groups)>count(cms_remote_components()[$host]))
                throw new InvalidArgumentException('Invalid remote source inventory.');
            $seen=[];
            if($host==='ubuntu-org'){
                $db->prepare('DELETE FROM cms_org_package_inventory WHERE host=?')->execute([$host]);
                $db->prepare('DELETE FROM cms_remote_release_inventory WHERE host=?')->execute([$host]);
            }
            foreach($groups as $g){
                if(!is_array($g)||
                   ($host!=='ubuntu-org'&&(count($g)!==4||array_diff(array_keys($g),['component','commit','target_sha256','baseline_sha256'])))||
                   !is_string($g['component']??null)||!isset(cms_remote_components()[$host][$g['component']])||
                   isset($seen[$g['component']])||!cms_remote_hex($g['commit']??null,40)||
                   !cms_remote_hex($g['target_sha256']??null,64)||!cms_remote_hex($g['baseline_sha256']??null,64))
                    throw new InvalidArgumentException('Invalid remote inventory group.');
                $seen[$g['component']]=true;
                if($host==='ubuntu-org'){
                    $details=cms_org_package_preview($g,$resolveReceiptKey??'cms_remote_receipt_key');
                    $db->prepare('INSERT INTO cms_org_package_inventory VALUES(?,?,?,?,?)')
                       ->execute([$host,$g['commit'],$g['target_sha256'],$g['baseline_sha256'],$details]);
                }
                $db->prepare("INSERT INTO cms_remote_release_inventory VALUES(?,?,?,?,?,?)
                    ON CONFLICT(host,component) DO UPDATE SET commit_sha=excluded.commit_sha,
                    target_sha256=excluded.target_sha256,baseline_sha256=excluded.baseline_sha256,
                    checked_at=excluded.checked_at")
                    ->execute([$host,$g['component'],$g['commit'],$g['target_sha256'],$g['baseline_sha256'],$now]);
            }
            $db->commit();return ['ok'=>true,'host'=>$host];
        }
        if($op==='claim'){
            // Expired delivery is never requeued as a new operation. A late
            // authenticated receipt may reconcile the same immutable ID.
            $db->prepare("UPDATE cms_remote_release_requests SET state='interrupted',updated_at=?,
                 error='Release expired without verified receipt; review local journal.'
                 WHERE host=? AND state IN ('queued','delivered') AND expires_at<?")
                 ->execute([$now,$host,$now]);
            $q=$db->prepare("SELECT id,body_json FROM cms_remote_release_requests
                  WHERE host=? AND state IN ('queued','delivered') AND expires_at>=?
                  ORDER BY created_at,id LIMIT 1");
            $q->execute([$host,$now]);$r=$q->fetch(PDO::FETCH_ASSOC);
            if(!$r){$db->commit();return ['ok'=>true,'host'=>$host,'request'=>null];}
            $db->prepare("UPDATE cms_remote_release_requests SET state='delivered',updated_at=?
                         WHERE id=? AND host=? AND state='queued'")->execute([$now,$r['id'],$host]);
            $request=json_decode($r['body_json'],true,12,JSON_THROW_ON_ERROR);
            $db->commit();
            return ['ok'=>true,'host'=>$host,'request'=>$request,
                 'signature'=>hash_hmac('sha256',cms_remote_canonical($request),$key)];
        }
        $receipt=$m['receipt']??null;
        $sig=$m['receipt_signature']??null;
        $public=($resolveReceiptKey??'cms_remote_receipt_key')($host);
        if(!is_array($receipt)||!cms_remote_hex($sig,128)||!is_string($public)||strlen($public)!==32||
           !function_exists('sodium_crypto_sign_verify_detached')||
           !sodium_crypto_sign_verify_detached(hex2bin($sig),cms_remote_canonical($receipt),$public))
            throw new RuntimeException('Root release receipt signature did not verify.');
        $fields=['id','plan_id','host','component','action','state','updated_at','result_code'];
        if(!is_array($receipt)||count($receipt)!==count($fields)||array_diff(array_keys($receipt),$fields)||
           !cms_remote_hex($receipt['id']??null,32)||!cms_remote_hex($receipt['plan_id']??null,32)||
           ($receipt['host']??null)!==$host||!is_int($receipt['updated_at']??null)||
           $receipt['updated_at']>$now+120||$receipt['updated_at']<$now-86400||
           !in_array($receipt['state']??null,['verified','rolled_back','failed','interrupted'],true)||
           !in_array($receipt['result_code']??null,['ok','ok_reboot_required','operator_review_required','local_release_refused_or_failed'],true))
            throw new InvalidArgumentException('Invalid remote release receipt.');
        $q=$db->prepare("SELECT * FROM cms_remote_release_requests WHERE id=? AND host=?");
        $q->execute([$receipt['id'],$host]);$r=$q->fetch(PDO::FETCH_ASSOC);
        if(!$r)throw new InvalidArgumentException('Unknown remote release receipt.');
        $request=json_decode($r['body_json'],true,12,JSON_THROW_ON_ERROR);
        foreach(['plan_id','host','component','action'] as $field)
            if(($receipt[$field]??null)!==($request[$field]??null))throw new InvalidArgumentException('Receipt identity mismatch.');
        $expected=$r['action']==='apply'?'verified':'rolled_back';
        $good=$receipt['state']===$expected && ($receipt['result_code']==='ok'||($host==='ubuntu-org'&&$r['action']==='apply'&&$receipt['result_code']==='ok_reboot_required'));
        if(!$good&&!in_array($receipt['state'],['failed','interrupted'],true))
            throw new InvalidArgumentException('Unexpected terminal release state.');
        $encoded=cms_remote_canonical($receipt);
        $state=$good?'done':($receipt['state']==='interrupted'?'interrupted':'failed');
        if(in_array($r['state'],['done','failed'],true)){
            if($r['state']!==$state||$r['result_json']!==$encoded)
                throw new InvalidArgumentException('Conflicting remote release receipt.');
        }elseif(in_array($r['state'],['delivered','interrupted'],true)){
            $db->prepare("UPDATE cms_remote_release_requests SET state=?,updated_at=?,result_json=?,error=?
                         WHERE id=? AND host=?")->execute([$state,$now,$encoded,$good?'':'Local release not verified',$r['id'],$host]);
        }else throw new InvalidArgumentException('Remote request not delivered.');
        $db->commit();return ['ok'=>true,'host'=>$host,'id'=>$receipt['id']];
    }catch(Throwable $e){if($db->inTransaction())$db->rollBack();throw $e;}
}

function cms_remote_find_plan(PDO $db,string $id): ?array {
    cms_remote_schema($db);
    if(!cms_remote_hex($id,32))return null;
    $q=$db->prepare('SELECT * FROM cms_remote_release_plans WHERE id=?');
    $q->execute([$id]);$row=$q->fetch(PDO::FETCH_ASSOC);return $row?:null;
}
function cms_org_plan_matches(PDO $db,array $plan,?array $inventory): bool {
    if(!$inventory||!isset($inventory['packages_json']))return false;
    $q=$db->prepare('SELECT packages_json FROM cms_org_package_plans WHERE plan_id=?');
    $q->execute([$plan['id']]);$details=$q->fetchColumn();
    return is_string($details)&&hash_equals($details,$inventory['packages_json']);
}
function cms_remote_password(PDO $db,string $password): void {
    $q=$db->prepare('SELECT password_hash FROM cms_admins WHERE id=?');
    $q->execute([(int)$_SESSION['cms_admin_id']]);$hash=$q->fetchColumn();
    if(!is_string($hash)||!password_verify($password,$hash))
        throw new InvalidArgumentException('Administrator password was incorrect.');
}
function cms_remote_plan(PDO $db,string $host,string $component,string $commit,?int $now=null): string {
    cms_need_admin();$now??=time();
    $item=cms_remote_inventory($db,$host,$component,$now);
    if(!$item||$item['commit_sha']!==$commit||
       hash_equals($item['target_sha256'],$item['baseline_sha256']))
        throw new InvalidArgumentException('Fresh enrolled remote inventory and changed code required.');
    $db->beginTransaction();
    try{
        $q=$db->prepare("SELECT COUNT(*) FROM cms_remote_release_plans
                    WHERE host=? AND source_path=? AND state IN ('planned','approved')");
        $q->execute([$host,$component]);
        if((int)$q->fetchColumn()>=3)throw new InvalidArgumentException('Too many pending remote plans.');
        $id=bin2hex(random_bytes(16));
        $db->prepare("INSERT INTO cms_remote_release_plans
             (id,host,source_path,commit_sha,target_sha256,baseline_sha256,state,created_by,created_at)
             VALUES(?,?,?,?,?,?,'planned',?,?)")
             ->execute([$id,$host,$component,$commit,$item['target_sha256'],$item['baseline_sha256'],
                       (int)$_SESSION['cms_admin_id'],$now]);
        if($host==='ubuntu-org'){
            if(!isset($item['packages_json']))throw new InvalidArgumentException('Missing verified package details.');
            $db->prepare('INSERT INTO cms_org_package_plans VALUES(?,?)')->execute([$id,$item['packages_json']]);
        }
        cms_audit($db,'plan-remote-release',$host.':'.$component.':'.substr($commit,0,12));
        $db->commit();return $id;
    }catch(Throwable $e){if($db->inTransaction())$db->rollBack();throw $e;}
}
function cms_remote_approve(PDO $db,string $id,string $password,string $confirmation,?int $now=null): void {
    cms_need_admin();$now??=time();
    $plan=cms_remote_find_plan($db,$id);
    if(!$plan||$plan['state']!=='planned'||$now<(int)$plan['created_at']||
       $now-(int)$plan['created_at']>3600||
       !hash_equals('APPROVE '.substr($plan[$plan['host']==='ubuntu-org'?'target_sha256':'commit_sha'],0,12),$confirmation))
        throw new InvalidArgumentException('Remote plan is invalid, expired, or confirmation differs.');
    cms_remote_password($db,$password);
    $inventory=cms_remote_inventory($db,$plan['host'],$plan['source_path'],$now);
    if($plan['host']==='ubuntu-org'&&!cms_org_plan_matches($db,$plan,$inventory))
        throw new InvalidArgumentException('Verified package details changed; plan again.');
    if(!$inventory||$inventory['commit_sha']!==$plan['commit_sha']||
       !hash_equals($inventory['target_sha256'],$plan['target_sha256'])||
       !hash_equals($inventory['baseline_sha256'],$plan['baseline_sha256']))
        throw new InvalidArgumentException('Remote inventory changed; create a fresh plan.');
    $db->beginTransaction();
    try{
        $q=$db->prepare("UPDATE cms_remote_release_plans SET state='approved',approved_at=?
                        WHERE id=? AND state='planned'");
        $q->execute([$now,$id]);
        if($q->rowCount()!==1)throw new InvalidArgumentException('Remote plan already processed.');
        cms_audit($db,'approve-remote-release',$plan['host'].':'.$id);
        $db->commit();
    }catch(Throwable $e){if($db->inTransaction())$db->rollBack();throw $e;}
}
function cms_remote_cancel(PDO $db,string $id): void {
    cms_need_admin();
    $db->beginTransaction();
    try{
        $q=$db->prepare("SELECT COUNT(*) FROM cms_remote_release_requests
                         WHERE plan_id=? AND state IN ('queued','delivered','interrupted')");
        $q->execute([$id]);
        if((int)$q->fetchColumn()>0)throw new InvalidArgumentException('Remote execution outstanding; inspect receipt first.');
        $q=$db->prepare("UPDATE cms_remote_release_plans SET state='canceled'
                         WHERE id=? AND state IN ('planned','approved')");
        $q->execute([$id]);
        if($q->rowCount()!==1)throw new InvalidArgumentException('Unknown active remote plan.');
        cms_audit($db,'cancel-remote-release',$id);$db->commit();
    }catch(Throwable $e){if($db->inTransaction())$db->rollBack();throw $e;}
}
function cms_remote_enqueue(PDO $db,string $action,string $id,string $password,string $confirmation,?int $now=null): string {
    cms_need_admin();$now??=time();
    $plan=cms_remote_find_plan($db,$id);
    if(!$plan||$plan['state']!=='approved'||!in_array($action,['apply','rollback'],true)||
       !hash_equals(($action==='apply'?'DEPLOY ':'ROLLBACK ').substr($plan[$plan['host']==='ubuntu-org'?'target_sha256':'commit_sha'],0,12),$confirmation))
        throw new InvalidArgumentException('Invalid remote deployment approval.');
    if($plan['host']==='ubuntu-org'&&$action==='rollback')
        throw new InvalidArgumentException('OS packages require local recovery; no automatic downgrade.');
    cms_remote_password($db,$password);
    $inventory=cms_remote_inventory($db,$plan['host'],$plan['source_path'],$now);
    if(!$inventory)throw new InvalidArgumentException('Enrolled host inventory is unavailable.');
    if($plan['host']==='ubuntu-org'&&!cms_org_plan_matches($db,$plan,$inventory))
        throw new InvalidArgumentException('Verified package details changed; plan again.');
    if($action==='apply'){
        if($now<(int)$plan['approved_at']||$now-(int)$plan['approved_at']>86400||
           $inventory['commit_sha']!==$plan['commit_sha']||
           !hash_equals($inventory['target_sha256'],$plan['target_sha256'])||
           !hash_equals($inventory['baseline_sha256'],$plan['baseline_sha256']))
            throw new InvalidArgumentException('Remote source or baseline changed; approve a new plan.');
    }elseif(!hash_equals($inventory['baseline_sha256'],$plan['target_sha256'])){
        throw new InvalidArgumentException('Installed remote source changed; inspect local rollback journal.');
    }
    $db->beginTransaction();
    try{
        $q=$db->prepare("SELECT COUNT(*) FROM cms_remote_release_requests
                         WHERE host=? AND state IN ('queued','delivered','interrupted')");
        $q->execute([$plan['host']]);
        if((int)$q->fetchColumn()>0)throw new InvalidArgumentException('Previous remote release requires a terminal receipt or operator review.');
        if($action==='rollback'){
            $q=$db->prepare("SELECT result_json FROM cms_remote_release_requests
                            WHERE plan_id=? AND action='apply' AND state='done'");
            $q->execute([$id]);$data=$q->fetchColumn();
            $receipt=is_string($data)?json_decode($data,true):null;
            if(!is_array($receipt)||($receipt['state']??null)!=='verified')
                throw new InvalidArgumentException('Verified remote deployment receipt required.');
        }
        $request=bin2hex(random_bytes(16));
        $envelope=['id'=>$request,'plan_id'=>$id,'host'=>$plan['host'],'component'=>$plan['source_path'],
            'commit'=>$plan['commit_sha'],'target_sha256'=>$plan['target_sha256'],
            'baseline_sha256'=>$plan['baseline_sha256'],'action'=>$action,
            'issued_at'=>$now,'expires_at'=>$now+900];
        $db->prepare("INSERT INTO cms_remote_release_requests
          (id,plan_id,host,action,state,body_json,created_at,updated_at,expires_at)
          VALUES(?,?,?,?,'queued',?,?,?,?)")
          ->execute([$request,$id,$plan['host'],$action,cms_remote_canonical($envelope),$now,$now,$now+900]);
        cms_audit($db,'queue-remote-'.$action,$plan['host'].':'.$id);
        $db->commit();return $request;
    }catch(Throwable $e){if($db->inTransaction())$db->rollBack();throw $e;}
}
