<?php
declare(strict_types=1);
// Public host has no Sentinal control endpoint, credentials or raw telemetry.
function cms_sentinal_dispatch(string $path): void {
    if ($path === '/admin/sentinal' || str_starts_with($path, '/admin/sentinal/')) {
        $peer=(string)($_SERVER['REMOTE_ADDR']??'');
        if (!filter_var($peer,FILTER_VALIDATE_IP)) $peer='unknown';
        error_log('Sentinal control denied on public CMS; socket_peer='.$peer);
        http_response_code(403);
        header('Cache-Control: no-store');
        header('Content-Type: text/plain; charset=utf-8');
        exit('Sentinal administration is available only on the local controller.');
    }
    if ($path !== '/sentinal' && $path !== '/sentinal/') return;
    $method=(string)($_SERVER['REQUEST_METHOD']??'GET');
    if ($method !== 'GET' && $method !== 'HEAD') {
        header('Allow: GET, HEAD'); http_response_code(405); exit;
    }
    // Fixed filename outside web root. Accept only the exact constant export.
    $file=dirname(__DIR__,2).'/private/sirus-cms/sentinal/public.html';
    $expected='1bbac3014220df625c0066aca25f53d1ceace74fea253d7295573eb082ee1f77';
    $body=@file_get_contents($file,false,null,0,826);
    if ($body===false || strlen($body)!==825 || !hash_equals($expected,hash('sha256',$body))) {
        http_response_code(503);
        header('Cache-Control: no-store');
        header('Content-Type: text/plain; charset=utf-8');
        exit('Public Sentinal display not provisioned.');
    }
    header('Content-Type: text/html; charset=utf-8');
    header("Content-Security-Policy: default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'");
    header('X-Content-Type-Options: nosniff');
    header('Cache-Control: no-store');
    if ($method==='GET') echo $body;
    exit;
}
