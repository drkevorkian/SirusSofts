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
    WITH RECURSIVE n(i) AS (SELECT 10 UNION ALL SELECT i+1 FROM n WHERE i<8200)
    INSERT INTO cms_ai_documents SELECT i,"mechanics","Fixture","","Exact count fixture",1 FROM n');
// Retain exactly the full reviewed selection at the new limit.
$db->exec('DELETE FROM cms_ai_documents WHERE id=8200');
[$largeHead,$largeBody]=explode("\n",cms_ai_build_knowledge_batch($db),2);
$large=json_decode($largeHead,true,16,JSON_THROW_ON_ERROR);
if($large['records']!==8192 || substr_count($largeBody,"\n")!==8192
    || $large['size']!==strlen($largeBody) || $large['sha256']!==hash('sha256',$largeBody)){
    throw new RuntimeException('Complete bounded snapshot was not preserved.');
}
$db->exec('INSERT INTO cms_ai_documents VALUES (8200,"mechanics","Fixture","","Overflow fixture",1)');
try{cms_ai_build_knowledge_batch($db);throw new RuntimeException('Accepted oversized batch.');}
catch(LengthException){}
// Reproduce the current reviewed 3,104-reference mix, including its last row.
$db->exec('DELETE FROM cms_ai_documents; INSERT INTO cms_ai_profiles VALUES ("physics",1);
    WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM n WHERE i<3103)
    INSERT INTO cms_ai_documents SELECT i,"mechanics","Fixture","","Synthetic service reference",1 FROM n;
    INSERT INTO cms_ai_documents VALUES (3104,"physics","Last fixture","","Final physics fixture",1),
      (3105,"mechanics","Unreviewed","","Do not publish this",0),
      (3106,"science","Disabled","","Do not publish this",1)');
[$header,$payload]=explode("\n",cms_ai_build_knowledge_batch($db),2);
$selected=json_decode($header,true,16,JSON_THROW_ON_ERROR);
if($selected['records']!==3104 || substr_count($payload,"\n")!==3104
    || $selected['size']!==strlen($payload) || $selected['sha256']!==hash('sha256',$payload)
    || str_contains($payload,'Do not publish this') || !str_contains($payload,'Final physics fixture')){
    throw new RuntimeException('The 3,104-reference snapshot was not preserved.');
}
// Independently exercise the unchanged byte bound below the record limit.
$db->exec('DELETE FROM cms_ai_documents;
    WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM n WHERE i<290)
    INSERT INTO cms_ai_documents SELECT i,"mechanics","Fixture","",replace(hex(zeroblob(30000)),"00","xx"),1 FROM n');
try{cms_ai_build_knowledge_batch($db);throw new RuntimeException('Accepted oversized bytes.');}
catch(LengthException){}
echo "PASS: PHP CMS accepted 3,104 and 8,192 complete references; 8,193 and over 16 MiB refused. No data sent.\n";
