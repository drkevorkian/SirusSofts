<?php
declare(strict_types=1);

require_once __DIR__.'/ai_knowledge_batch.php';

final class CmsJarvisRelayUnavailable extends RuntimeException {}
final class CmsJarvisPublishUnconfirmed extends RuntimeException {}

function cms_ai_knowledge_mac(string $key,string $domain,string $time,string $nonce,string $digest,int $value):string {
    return hash_hmac('sha256',implode("\n",[$domain,$time,$nonce,$digest,(string)$value]),$key);
}

/** Dedicated loopback relay only. Neither its port nor the body comes from the browser. */
function cms_ai_send_knowledge(PDO $db):int {
    cms_need_admin();
    $port=filter_var(getenv('SIRUS_AI_KNOWLEDGE_RELAY_PORT'),FILTER_VALIDATE_INT,
        ['options'=>['min_range'=>1024,'max_range'=>65535]]);
    $keyPath=cms_private_directory().'/knowledge-publisher.key';
    if($port===false||!extension_loaded('curl')||is_link($keyPath)||!is_file($keyPath)||
       filesize($keyPath)!==32||(fileperms($keyPath)&0077)!==0){
        throw new CmsJarvisRelayUnavailable('Private Jarvis knowledge relay is not configured.');
    }
    $key=file_get_contents($keyPath,false,null,0,33);
    if(!is_string($key)||strlen($key)!==32)throw new CmsJarvisRelayUnavailable('Private Jarvis knowledge key is not configured.');
    $lockPath=cms_private_directory().'/knowledge-publish.lock';
    if(is_link($lockPath))throw new RuntimeException('Invalid private Jarvis publish lock.');
    $lock=@fopen($lockPath,'c');
    if($lock===false)throw new RuntimeException('Cannot open the private Jarvis publish lock.');
    try{
        if(!flock($lock,LOCK_EX|LOCK_NB))throw new RuntimeException('A Jarvis publish is already running.');
        return cms_ai_publish_locked($db,$port,$key);
    }finally{
        fclose($lock);
    }
}

function cms_ai_publish_locked(PDO $db,int $port,string $key):int {
    $batch=cms_ai_build_knowledge_batch($db);
    $headerEnd=strpos($batch,"\n");
    $manifest=json_decode(substr($batch,0,$headerEnd),true,16,JSON_THROW_ON_ERROR);
    $digest=hash('sha256',$batch);
    $time=(string)time();
    $nonce=bin2hex(random_bytes(16));
    $signature=cms_ai_knowledge_mac($key,'sirus-knowledge-publish-v1',$time,$nonce,$digest,strlen($batch));
    $raw='';
    $curl=curl_init('http://127.0.0.1:'.$port.'/v1/knowledge');
    curl_setopt_array($curl,[
        CURLOPT_POST=>true,CURLOPT_POSTFIELDS=>$batch,CURLOPT_CONNECTTIMEOUT=>2,CURLOPT_TIMEOUT=>25,
        CURLOPT_FOLLOWLOCATION=>false,CURLOPT_PROXY=>'',CURLOPT_MAXREDIRS=>0,
        CURLOPT_HTTPHEADER=>['Content-Type: application/octet-stream','Accept: application/json','Expect:',
            'X-Jarvis-Time: '.$time,'X-Jarvis-Nonce: '.$nonce,'X-Jarvis-Batch: '.$digest,
            'X-Jarvis-Signature: '.$signature],
        CURLOPT_WRITEFUNCTION=>static function($handle,string $chunk)use(&$raw):int {
            if(strlen($raw)+strlen($chunk)>4096)return 0;
            $raw.=$chunk;
            return strlen($chunk);
        }
    ]);
    $ok=curl_exec($curl);
    $status=(int)curl_getinfo($curl,CURLINFO_HTTP_CODE);
    curl_close($curl);
    if($ok!==true||$status!==200){
        throw new CmsJarvisPublishUnconfirmed('Jarvis did not confirm publication.');
    }
    $answer=json_decode($raw,true,8);
    $count=$answer['records']??null;
    if(!is_array($answer)||($answer['status']??null)!=='published'||($answer['nonce']??null)!==$nonce||
       ($answer['sha256']??null)!==$digest||$count!==$manifest['records']||
       !is_string($answer['receipt']??null)||!hash_equals(
           cms_ai_knowledge_mac($key,'sirus-knowledge-receipt-v1',$time,$nonce,$digest,$count),$answer['receipt'])){
        throw new CmsJarvisPublishUnconfirmed('Jarvis did not provide a matching publication receipt.');
    }
    return $count;
}
