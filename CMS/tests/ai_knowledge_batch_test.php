<?php
declare(strict_types=1);
define('SIRUS_CMS_BOOTSTRAPPED',true);
require __DIR__.'/../app/ai_knowledge_batch.php';

$db=new PDO('sqlite::memory:');
$db->exec('CREATE TABLE cms_ai_documents (id INTEGER PRIMARY KEY, profile TEXT, title TEXT, source_url TEXT, content TEXT, reviewed INTEGER);
    CREATE TABLE cms_ai_profiles (slug TEXT, enabled INTEGER);
    INSERT INTO cms_ai_profiles VALUES ("mechanics",1),("science",0);
    INSERT INTO cms_ai_documents VALUES
      (1,"mechanics","Fixture révision","https://example.invalid/manual","Torque fixture",1),
      (2,"mechanics","Unreviewed","","Do not export",0),
      (3,"science","Disabled","","Do not export",1),
      (4,"mechanics","Second fixture","","Ukrainian fixture: вісь",1);');
$batch=cms_ai_build_knowledge_batch($db);
[$line,$body]=explode("\n",$batch,2);
$manifest=json_decode($line,true,512,JSON_THROW_ON_ERROR);
$rows=explode("\n",rtrim($body,"\n"));
if($manifest['size']!==strlen($body) || $manifest['sha256']!==hash('sha256',$body)
    || $manifest['records']!==2 || count($rows)!==2
    || str_contains($body,'Do not export') || !str_contains($body,'вісь')){
    throw new RuntimeException('Knowledge manifest or filter mismatch.');
}
if(in_array('--emit-fixture',$argv,true)){echo $batch;exit;}
$db->exec('UPDATE cms_ai_profiles SET enabled=0');
try{cms_ai_build_knowledge_batch($db);throw new RuntimeException('Accepted empty batch.');}
catch(DomainException){}
$db->exec('UPDATE cms_ai_profiles SET enabled=1 WHERE slug="mechanics";
    WITH RECURSIVE n(i) AS (SELECT 10 UNION ALL SELECT i+1 FROM n WHERE i<3010)
    INSERT INTO cms_ai_documents SELECT i,"mechanics","Fixture","","Exact count fixture",1 FROM n');
try{cms_ai_build_knowledge_batch($db);throw new RuntimeException('Accepted oversized batch.');}
catch(LengthException){}
echo "PHP batch selection, manifest, empty and oversized checks passed\n";
