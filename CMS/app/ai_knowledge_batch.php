<?php
declare(strict_types=1);

require_once __DIR__.'/ai_training.php';

/**
 * Produce the complete bounded batch before handing any bytes to a transport.
 * Only the existing reviewed, enabled-profile knowledge selection is used.
 * The manifest checks completeness, not provenance; transport must authenticate
 * the producer and bind the response to the requested batch.
 */
function cms_ai_build_knowledge_batch(PDO $db): string {
    $body='';
    $count=0;
    foreach(cms_ai_export_records($db,'knowledge') as $row){
        $line=json_encode($row,JSON_UNESCAPED_UNICODE|JSON_THROW_ON_ERROR)."\n";
        if(++$count>3000 || strlen($body)+strlen($line)>16*1024*1024){
            throw new LengthException('Knowledge batch exceeds the reader limits.');
        }
        $body.=$line;
    }
    if($count===0){
        throw new DomainException('No reviewed knowledge is available to publish.');
    }
    return json_encode([
        'kind'=>'sirus-ai-knowledge-batch-v1',
        'size'=>strlen($body),
        'records'=>$count,
        'sha256'=>hash('sha256',$body)
    ],JSON_THROW_ON_ERROR)."\n".$body;
}
