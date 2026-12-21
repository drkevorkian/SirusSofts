<?php
declare(strict_types=1);
// Only an intentionally started CLI fixture may run this file.
if(PHP_SAPI!=='cli'||getenv('SIRUS_KNOWLEDGE_TEST')!=='1'){http_response_code(404);exit(1);}
define('SIRUS_CMS_BOOTSTRAPPED',true);
require_once __DIR__.'/../app/core.php';
require_once __DIR__.'/../app/ai_training.php';
$db=new PDO('sqlite::memory:',null,null,[PDO::ATTR_DEFAULT_FETCH_MODE=>PDO::FETCH_ASSOC]);
$db->exec('CREATE TABLE cms_ai_documents (id INTEGER PRIMARY KEY, profile TEXT, title TEXT, source_url TEXT, content TEXT, reviewed INTEGER);
 CREATE TABLE cms_ai_profiles (slug TEXT, enabled INTEGER);
 CREATE TABLE cms_audit (at TEXT, username TEXT, action TEXT, reference TEXT);
 INSERT INTO cms_ai_profiles VALUES ("mechanics",1);
 INSERT INTO cms_ai_documents VALUES (1,"mechanics","Fixture","","Torque fixture",1),
 (2,"mechanics","Unreviewed","","Restricted fixture",0);');
if(in_array('--large-fixture',$argv,true)){
    $db->exec('INSERT INTO cms_ai_profiles VALUES ("physics",1),("science",0);
       WITH RECURSIVE n(i) AS (SELECT 3 UNION ALL SELECT i+1 FROM n WHERE i<3104)
       INSERT INTO cms_ai_documents SELECT i,"mechanics","Fixture","","Synthetic service reference",1 FROM n;
       INSERT INTO cms_ai_documents VALUES (3105,"physics","Fixture","","Final physics fixture",1),
       (3106,"science","Disabled","", "Do not include disabled reference",1);');
}
$_SESSION=in_array('--guest',$argv,true)?[]:['cms_admin_id'=>1,'cms_username'=>'fixture-admin'];
$showFlash=in_array('--show-flash',$argv,true);
if(in_array('--break-audit',$argv,true))$db->exec('DROP TABLE cms_audit');
register_shutdown_function(static function()use($db,$showFlash):void {
    if($showFlash){
        echo json_encode(['status'=>http_response_code(),'flash'=>cms_take_flash()]),PHP_EOL;
        return;
    }
    $row=$db->query('SELECT action,reference FROM cms_audit')->fetch();
    if($row)echo json_encode($row),PHP_EOL;
});
cms_ai_post($db,'publish_knowledge');
