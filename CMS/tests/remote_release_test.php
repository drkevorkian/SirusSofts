<?php
declare(strict_types=1);
define('SIRUS_CMS_BOOTSTRAPPED',true);
require dirname(__DIR__).'/app/remote_releases.php';

function expect_remote(bool $value,string $message): void {
    if(!$value)throw new RuntimeException($message);
}
function refused(callable $call): void {
    try{$call();}catch(Throwable $e){return;}
    throw new RuntimeException('Expected refusal');
}
$db=new PDO('sqlite::memory:',null,null,[PDO::ATTR_ERRMODE=>PDO::ERRMODE_EXCEPTION]);
cms_remote_schema($db);
$key=str_repeat("K",32);$resolve=static fn(string $host):string=>$host==='gentoo-home'?$key:'';
$receiptPair=sodium_crypto_sign_keypair();
$receiptSecret=sodium_crypto_sign_secretkey($receiptPair);
$receiptPublic=sodium_crypto_sign_publickey($receiptPair);
$now=100;
$host='gentoo-home';$id=str_repeat('a',32);$plan=str_repeat('b',32);$commit=str_repeat('c',40);
$target=str_repeat('d',64);$baseline=str_repeat('e',64);
$group=['component'=>'JARVIS:runtime','commit'=>$commit,'target_sha256'=>$target,'baseline_sha256'=>$baseline];
function remote_call(PDO $db,array $msg,string $key,callable $resolve,int $now): array {
    $body=cms_remote_canonical($msg);
    global $receiptPublic;
    return cms_remote_request($db,$body,hash_hmac('sha256',$body,$key),$resolve,$now,
        static fn(string $host):string=>$host==='gentoo-home'?$receiptPublic:'');
}
$inventory=['host'=>$host,'op'=>'inventory','sent_at'=>$now,'nonce'=>str_repeat('1',32),'groups'=>[$group]];
expect_remote(remote_call($db,$inventory,$key,$resolve,$now)['ok'],'inventory');
refused(fn()=>remote_call($db,$inventory,$key,$resolve,$now));
refused(fn()=>remote_call($db,array_replace($inventory,['nonce'=>str_repeat('2',32),'groups'=>[array_replace($group,['component'=>'../bad'])]]),$key,$resolve,$now));
$envelope=['id'=>$id,'plan_id'=>$plan,'host'=>$host,'component'=>'JARVIS:runtime','commit'=>$commit,
    'target_sha256'=>$target,'baseline_sha256'=>$baseline,'action'=>'apply','issued_at'=>$now,'expires_at'=>200];
$db->prepare("INSERT INTO cms_remote_release_requests
    (id,plan_id,host,action,state,body_json,created_at,updated_at,expires_at)
    VALUES(?,?,?,'apply','queued',?,?,?,?)")->execute([$id,$plan,$host,cms_remote_canonical($envelope),$now,$now,200]);
$claim=['host'=>$host,'op'=>'claim','sent_at'=>$now,'nonce'=>str_repeat('3',32)];
$first=remote_call($db,$claim,$key,$resolve,$now);
expect_remote($first['request']['id']===$id,'claim exact ID');
expect_remote(hash_equals($first['signature'],hash_hmac('sha256',cms_remote_canonical($envelope),$key)),'signed request');
$again=remote_call($db,array_replace($claim,['nonce'=>str_repeat('4',32)]),$key,$resolve,$now);
expect_remote($again['request']===$first['request'],'same immutable delivered request');
refused(fn()=>remote_call($db,array_replace($claim,['host'=>'ubuntu-org','nonce'=>str_repeat('5',32)]),$key,$resolve,$now));
$expired=remote_call($db,array_replace($claim,['sent_at'=>201,'nonce'=>str_repeat('6',32)]),$key,$resolve,201);
expect_remote($expired['request']===null,'no new delivery on expiry');
expect_remote($db->query('SELECT state FROM cms_remote_release_requests')->fetchColumn()==='interrupted','expiry marked interrupted');
$receipt=['id'=>$id,'plan_id'=>$plan,'host'=>$host,'component'=>'JARVIS:runtime','action'=>'apply','state'=>'verified','updated_at'=>202,'result_code'=>'ok'];
$msg=['host'=>$host,'op'=>'receipt','sent_at'=>202,'nonce'=>str_repeat('7',32),'receipt'=>$receipt,'receipt_signature'=>bin2hex(sodium_crypto_sign_detached(cms_remote_canonical($receipt),$receiptSecret))];
expect_remote(remote_call($db,$msg,$key,$resolve,202)['id']===$id,'late exact receipt');
expect_remote($db->query('SELECT state FROM cms_remote_release_requests')->fetchColumn()==='done','late verified result persisted');
expect_remote(remote_call($db,array_replace($msg,['nonce'=>str_repeat('8',32)]),$key,$resolve,202)['ok'],'identical terminal receipt replay acknowledged');
refused(fn()=>remote_call($db,array_replace($msg,['nonce'=>str_repeat('9',32),'receipt'=>array_replace($receipt,['component'=>'gentoo-node/client.py'])]),$key,$resolve,202));
echo "PASS remote update transport: enrollment, scope, replay, immutable delivery, expiry and reconciliation\n";

// Independent honeypot root signature binds the exact displayed package list.
$org='ubuntu-org';$orgKey=str_repeat("O",32);
$orgPair=sodium_crypto_sign_keypair();
$orgSecret=sodium_crypto_sign_secretkey($orgPair);
$orgPublic=sodium_crypto_sign_publickey($orgPair);
$packages=[['libc6','2.43-2ubuntu2.8','2.43-2ubuntu2.9'],['locales','2.43-2ubuntu2.8','2.43-2ubuntu2.9']];
$before=hash('sha256',json_encode([['libc6','2.43-2ubuntu2.8'],['locales','2.43-2ubuntu2.8']]));
$after=hash('sha256',json_encode([['libc6','2.43-2ubuntu2.9'],['locales','2.43-2ubuntu2.9']]));
$group=['component'=>'ORG:security-packages','commit'=>$commit,'target_sha256'=>$after,'baseline_sha256'=>$before,'packages'=>$packages];
$group['inventory_signature']=bin2hex(sodium_crypto_sign_detached(cms_remote_canonical($group),$orgSecret));
$orgCall=static function(array $m)use($db,$orgKey,$orgPublic,$org):array{
    $raw=cms_remote_canonical($m);
    return cms_remote_request($db,$raw,hash_hmac('sha256',$raw,$orgKey),static fn(string $h):string=>$h===$org?$orgKey:'',300,
        static fn(string $h):string=>$h===$org?$orgPublic:'');
};
$inv=['host'=>$org,'op'=>'inventory','sent_at'=>300,'nonce'=>str_repeat('a',32),'groups'=>[$group]];
expect_remote($orgCall($inv)['ok'],'root signed package inventory');
$details=$db->query("SELECT packages_json FROM cms_org_package_inventory WHERE host='ubuntu-org'")->fetchColumn();
expect_remote(json_decode($details,true)===$packages,'exact package list persisted');
$bad=$group;$bad['packages'][0][2]='2.43-2ubuntu2.99';
refused(fn()=>$orgCall(array_replace($inv,['nonce'=>str_repeat('b',32),'groups'=>[$bad]])));
expect_remote($db->query("SELECT packages_json FROM cms_org_package_inventory WHERE host='ubuntu-org'")->fetchColumn()===$details,'tampered package list cannot replace verified list');
$bad['inventory_signature']=bin2hex(sodium_crypto_sign_detached(cms_remote_canonical(array_diff_key($bad,['inventory_signature'=>true])),$orgSecret));
refused(fn()=>$orgCall(array_replace($inv,['nonce'=>str_repeat('c',32),'groups'=>[$bad]])));
$orgPlan=str_repeat('d',32);$orgId=str_repeat('e',32);
$db->prepare("INSERT INTO cms_org_package_plans VALUES(?,?)")->execute([$orgPlan,$details]);
expect_remote(cms_org_plan_matches($db,['id'=>$orgPlan],['packages_json'=>$details]),'exact approved details');
expect_remote(!cms_org_plan_matches($db,['id'=>$orgPlan],['packages_json'=>'[]']),'drifted details denied');
$req=['id'=>$orgId,'plan_id'=>$orgPlan,'host'=>$org,'component'=>'ORG:security-packages','commit'=>$commit,'target_sha256'=>$after,'baseline_sha256'=>$before,'action'=>'apply','issued_at'=>300,'expires_at'=>600];
$db->prepare("INSERT INTO cms_remote_release_requests
    (id,plan_id,host,action,state,body_json,created_at,updated_at,expires_at)
    VALUES(?,?,?,'apply','delivered',?,?,?,?)")->execute([$orgId,$orgPlan,$org,cms_remote_canonical($req),300,300,600]);
$receipt=['id'=>$orgId,'plan_id'=>$orgPlan,'host'=>$org,'component'=>'ORG:security-packages','action'=>'apply','state'=>'verified','updated_at'=>300,'result_code'=>'ok_reboot_required'];
$msg=['host'=>$org,'op'=>'receipt','sent_at'=>300,'nonce'=>str_repeat('f',32),'receipt'=>$receipt,'receipt_signature'=>bin2hex(sodium_crypto_sign_detached(cms_remote_canonical($receipt),$orgSecret))];
expect_remote($orgCall($msg)['id']===$orgId,'package reboot-required receipt');
expect_remote($db->query("SELECT state FROM cms_remote_release_requests WHERE host='ubuntu-org'")->fetchColumn()==='done','package success is not failed solely for reboot requirement');
echo "PASS isolated honeypot root-signed exact package preview and reboot-required receipt\n";
