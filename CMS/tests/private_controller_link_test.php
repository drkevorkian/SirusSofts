<?php
declare(strict_types=1);
define('SIRUS_CMS_BOOTSTRAPPED', true);
require dirname(__DIR__) . '/app/admin.php';

$key='SIRUS_CMS_PRIVATE_CONTROLLER_URL';
$previous=getenv($key);
try {
    $cases=[
        [null,null],
        ['https://controller.example.test:18690/private/dashboard','https://controller.example.test:18690/private/dashboard'],
        ['http://controller.example.test/dashboard',null],
        ['HTTPS://controller.example.test/dashboard',null],
        ['https://localhost/dashboard',null],
        ['https://127.0.0.1/dashboard',null],
        ['https://[::1]/dashboard',null],
        ['https://operator@controller.example.test/dashboard',null],
        ['https://controller.example.test/dashboard?token=fictional',null],
        ['https://controller.example.test/dashboard#fragment',null],
        ['https://controller.example.test/'.chr(92).'dashboard',null],
    ];
    foreach($cases as [$input,$expected]){
        putenv($input===null?$key:$key.'='.$input);
        if(cms_private_controller_url()!==$expected){
            throw new RuntimeException('Unexpected private controller link result');
        }
    }
    echo "Private controller link policy passed\n";
} finally {
    putenv($previous===false?$key:$key.'='.$previous);
}
