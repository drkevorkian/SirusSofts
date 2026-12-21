<?php
declare(strict_types=1);
define('SIRUS_CMS_BOOTSTRAPPED',true);
require dirname(__DIR__).'/app/core.php';
require dirname(__DIR__).'/app/ai_workspace.php';
require dirname(__DIR__).'/app/ai_api.php';

function check(bool $ok,string $message):void {
    if(!$ok)throw new RuntimeException('FAIL: '.$message);
}
$db=new PDO('sqlite::memory:');
$db->setAttribute(PDO::ATTR_ERRMODE,PDO::ERRMODE_EXCEPTION);
$db->setAttribute(PDO::ATTR_DEFAULT_FETCH_MODE,PDO::FETCH_ASSOC);
$db->exec('PRAGMA foreign_keys=ON');
cms_schema($db);
cms_ai_workspace_schema($db);
cms_ai_chat_schema($db);
$actor='admin:1';
$id=cms_ai_conversation_new($db,$actor,'Fixture');
cms_ai_message_add($db,$actor,$id,'user','How to program with PRIVATE_FIXTURE manual pages?');
cms_ai_message_add($db,$actor,$id,'assistant','PRIVATE_FIXTURE answer');
cms_ai_memory_save($db,$actor,'how to program C++ PRIVATE_FIXTURE memory',$id);
$identity=['role'=>'admin','account'=>$actor];
check(str_contains(cms_ai_api_context($db,$identity,'auto','how to program C++'),'PRIVATE_FIXTURE'),'fixture recalls prior private context');
$requests=[];
$gateway=static function(string $kind,string $path,?array $payload=null)use(&$requests):array {
    if($kind!=='input')throw new RuntimeException('Unexpected route');
    if($path==='/api/in/health')return ['local_only'=>true,'models'=>['windows'=>['sirussofts-coder']]];
    if($path!=='/api/in/jobs')throw new RuntimeException('Unexpected route');
    $requests[]=$payload;
    return ['job_id'=>str_pad(dechex(count($requests)),32,'0',STR_PAD_LEFT)];
};
$query='Google: how to program C++';
$job=cms_ai_api_request($db,$identity,['message'=>$query,'conversation_id'=>$id,'profile'=>'auto','use_manuals'=>true],$gateway);
$payload=$requests[0];
check($payload['messages']===[['role'=>'user','content'=>$query]],'explicit Google uses raw latest message only');
check($payload['use_manuals']===false && !isset($payload['manual_query']),'no manual retrieval');
check($payload['skip_knowledge']===true && $payload['local_only']===true,'local knowledge bypass');
check(!str_contains(json_encode($payload),'PRIVATE_FIXTURE'),'no private content forwarded');
$db->prepare("UPDATE cms_ai_requests SET state='completed' WHERE job_id=?")->execute([$job['job_id']]);
cms_ai_api_request($db,$identity,['message'=>'How to program C++?','conversation_id'=>$id,'profile'=>'auto','use_manuals'=>true],$gateway);
$ordinary=$requests[1];
check($ordinary['use_manuals']===true && $ordinary['manual_query']==='How to program C++?','normal manual route preserved');
check(str_contains(json_encode($ordinary),'PRIVATE_FIXTURE'),'normal history retrieval preserved');
foreach (['google: question',' Google SEARCH: question','Search Google for question','search the web for question','Search online for question','Google:'] as $q)
    check(cms_ai_api_google_turn($q),'explicit prefix recognized');
foreach (['how to google: question','this mentions Google search for question','ordinary question'] as $q)
    check(!cms_ai_api_google_turn($q),'non-prefix does not invoke Google');
echo "PASS: actual CMS request forwards only explicit Google question, no manual/history/recalled content; normal route preserved\n";

$labels=cms_ai_api_runtime_labels(['local_only'=>true,'coordinator_os'=>'Gentoo Linux',
    'workers'=>['cpu'=>true,'windows'=>true,'mac'=>false,'unknown'=>true],
    'worker_os'=>['cpu'=>'Gentoo Linux','windows'=>'Windows','mac'=>null,'unknown'=>'ignore']]);
check($labels===['coordinator_os'=>'Gentoo Linux','worker_os'=>['cpu'=>'Gentoo Linux','windows'=>'Windows','mac'=>null]],'bounded reported runtime labels; remote unknown stays null');
$bad=cms_ai_api_runtime_labels(['local_only'=>true,'coordinator_os'=>'<invalid>',
    'workers'=>['windows'=>true,'mac'=>'unknown'],'worker_os'=>['windows'=>str_repeat('x',49),'mac'=>'Mac']]);
check($bad===['coordinator_os'=>null,'worker_os'=>['windows'=>null]],'invalid labels and invalid worker keys are rejected');
check(cms_ai_api_runtime_labels([])===['coordinator_os'=>null,'worker_os'=>[]],'missing health stays unknown');
echo "PASS: runtime OS labels are reported only from bounded local health metadata\n";
