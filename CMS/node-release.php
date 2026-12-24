<?php
declare(strict_types=1);
header('Content-Type: application/json; charset=utf-8');
header('Cache-Control: no-store');
header('X-Content-Type-Options: nosniff');
$https=(!empty($_SERVER['HTTPS']) && strtolower((string)$_SERVER['HTTPS'])!=='off')
    || (int)($_SERVER['SERVER_PORT']??0)===443;
if(($_SERVER['REQUEST_METHOD']??'')!=='POST'||!$https){
    http_response_code(405);exit('{"ok":false,"error":"HTTPS POST required"}');
}
define('SIRUS_CMS_BOOTSTRAPPED',true);
require __DIR__.'/app/core.php';
require __DIR__.'/app/remote_releases.php';
try{
    $body=file_get_contents('php://input',false,null,0,8193);
    if(!is_string($body)||strlen($body)>8192)throw new InvalidArgumentException('Invalid release envelope.');
    $result=cms_remote_request(cms_db(),$body,strtolower((string)($_SERVER['HTTP_X_SIRUS_RELEASE_SIGNATURE']??'')),'cms_remote_key');
    echo json_encode($result,JSON_THROW_ON_ERROR);
}catch(Throwable $error){
    error_log('Remote release transport denied: '.get_class($error));
    http_response_code(401);echo '{"ok":false,"error":"Remote release request denied"}';
}
