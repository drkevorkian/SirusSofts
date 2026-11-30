<?php
declare(strict_types=1);
require dirname(__DIR__) . '/app/node_registry.php';
if (!extension_loaded('pdo_sqlite')) { fwrite(STDERR, "pdo_sqlite required\n"); exit(2); }
function nodeCheck(bool $ok, string $message): void {
    if (!$ok) { throw new RuntimeException($message); }
}
$dir = sys_get_temp_dir() . '/sirus-node-' . bin2hex(random_bytes(8));
if (!mkdir($dir, 0700)) { throw new RuntimeException('mkdir failed'); }
try {
    $registry = new SirusNodeRegistry($dir . '/nodes.sqlite');
    $key = random_bytes(32);
    $now = 1794154000;
    $data = [
        'node_id' => 'gentoo-home', 'sent_at' => $now, 'nonce' => bin2hex(random_bytes(16)),
        'os' => 'gentoo', 'init' => 'openrc', 'agent_version' => '0.1.0',
        'cpu_threads' => 16, 'ram_bytes' => 34359738368,
        'gpu_vendors' => ['0x10de', '0x1002'], 'capabilities' => ['compute','index'],
    ];
    $body = json_encode($data, JSON_THROW_ON_ERROR);
    $sig = hash_hmac('sha256', $body, $key);
    $resolve = fn (string $id): string => $id === 'gentoo-home' ? $key : '';
    $result = $registry->acceptHeartbeat($body, $sig, $resolve, $now);
    nodeCheck($result['accepted'] === true, 'Signed heartbeat accepted');
    nodeCheck($registry->getNode('gentoo-home', $now)['health'] === 'online', 'Online node');
    nodeCheck($registry->getNode('gentoo-home', $now+600)['health'] === 'offline', 'Node interruption detected');
    foreach ([0=>'online',180=>'online',181=>'offline',43200=>'offline',43201=>'overdue'] as $offset=>$state) {
        nodeCheck(SirusNodeRegistry::publicStatuses($dir.'/nodes.sqlite',$now+$offset)
            === [['name'=>'gentoo-home','state'=>$state]], 'Public status boundary '.$offset);
    }
    try {
        SirusNodeRegistry::publicStatuses($dir.'/missing.sqlite',$now);
        throw new RuntimeException('Public status opened missing registry');
    } catch (InvalidArgumentException $expected) {}
    nodeCheck(!file_exists($dir.'/missing.sqlite'),'Public reader never creates registry');
    try {
        $registry->acceptHeartbeat($body, $sig, $resolve, $now);
        throw new RuntimeException('Replay accepted');
    } catch (RuntimeException $e) {
        nodeCheck(str_contains($e->getMessage(), 'Replayed'), 'Wrong replay exception');
    }
    $data['nonce'] = bin2hex(random_bytes(16));
    $body = json_encode($data, JSON_THROW_ON_ERROR);
    try {
        $registry->acceptHeartbeat($body, str_repeat('0', 64), $resolve, $now);
        throw new RuntimeException('Bad MAC accepted');
    } catch (RuntimeException $e) {
        nodeCheck(str_contains($e->getMessage(), 'authentication'), 'Wrong MAC exception');
    }
    try {
        $registry->acceptHeartbeat($body, hash_hmac('sha256', $body, $key), $resolve, $now+500);
        throw new RuntimeException('Stale heartbeat accepted');
    } catch (InvalidArgumentException $expected) {}
    $data['nonce'] = bin2hex(random_bytes(16));
    $data['metrics'] = [
        'cpu_pct'=>34.1,'cpu_temp_c'=>56.2,'load_1'=>1.3,
        'memory_used_bytes'=>1073741824,'disk_used_bytes'=>10737418240,
        'disk_total_bytes'=>107374182400,'uptime_seconds'=>1500,
        'gpus'=>[
          ['vendor'=>'0x10de','name'=>'NVIDIA GPU','usage_pct'=>49.3,
           'temp_c'=>61.0,'vram_used_bytes'=>536870912,'vram_total_bytes'=>2147483648],
          ['vendor'=>'0x1002','name'=>'AMD GPU','usage_pct'=>10.0,
           'temp_c'=>45.0,'vram_used_bytes'=>268435456,'vram_total_bytes'=>4294967296]
        ]
    ];
    $telemetry=json_encode($data,JSON_THROW_ON_ERROR);
    $registry->acceptHeartbeat($telemetry,hash_hmac('sha256',$telemetry,$key),$resolve,$now);
    $node=$registry->getNode('gentoo-home',$now);
    nodeCheck(abs($node['metrics']['cpu_pct']-34.1)<0.1,'Signed CPU usage retained');
    nodeCheck(count($node['metrics']['gpus'])===2,'Both GPUs retained');
    $bad=$data;
    $bad['nonce']=bin2hex(random_bytes(16));$bad['metrics']['cpu_pct']=999;
    $badBody=json_encode($bad,JSON_THROW_ON_ERROR);
    try{
        $registry->acceptHeartbeat($badBody,hash_hmac('sha256',$badBody,$key),$resolve,$now);
        throw new RuntimeException('Out-of-range CPU usage accepted');
    }catch(InvalidArgumentException $expected){}
    nodeCheck(count($registry->allNodes($now)) === 1, 'List recorded telemetry');
    nodeCheck(!isset($registry->allNodes($now)[0]['last_nonce']), 'Nonce excluded from admin telemetry');
    $registry->assignWorkload('job-example-0001','gentoo-home','example','compute');
    $jobs = $registry->workloadsFor('gentoo-home');
    nodeCheck(count($jobs) === 1 && $jobs[0]['state'] === 'queued', 'Assignment persisted');
    // Cross-platform signed Mac heartbeat and strict optional hardware schema.
    $macData=$data;
    $macData['node_id']='mac-research-01';
    $macData['os']='macos';
    $macData['init']='launchd';
    $macData['nonce']=bin2hex(random_bytes(16));
    $macData['metrics']=[
      'cpu_pct'=>41.5, 'memory_used_bytes'=>2147483648,
      'disk_used_bytes'=>10737418240, 'disk_total_bytes'=>107374182400,
      'uptime_seconds'=>3600, 'gpus'=>[
         ['vendor'=>'0x8086','name'=>'Intel HD Graphics 6000',
          'usage_pct'=>null,'temp_c'=>null,'vram_used_bytes'=>null,'vram_total_bytes'=>null]
      ], 'services'=>['sirus-mac-node'],
      'mac'=>['model'=>'MacBookAir7,2','arch'=>'x86_64','os_version'=>'14.8.9',
              'power_source'=>'AC','battery_pct'=>82,'sleep_assertion'=>true,
              'worker_cpu_target'=>90.0,'memory_pressure'=>'normal']
    ];
    $macResolver=fn(string $id): string=>$id==='mac-research-01'?$key:'';
    $macBody=json_encode($macData,JSON_THROW_ON_ERROR);
    $registry->acceptHeartbeat($macBody,hash_hmac('sha256',$macBody,$key),$macResolver,$now);
    nodeCheck(($registry->getNode('mac-research-01',$now)['metrics']['mac']['arch']??'')==='x86_64',
              'Mac telemetry preserved');
    $macData['nonce']=bin2hex(random_bytes(16));
    $macData['metrics']['mac']['worker_cpu_target']=101;
    $badMac=json_encode($macData,JSON_THROW_ON_ERROR);
    try {
        $registry->acceptHeartbeat($badMac,hash_hmac('sha256',$badMac,$key),$macResolver,$now);
        throw new RuntimeException('Invalid Mac CPU limit accepted');
    } catch(InvalidArgumentException $expected){}
    // New macOS 0.2 telemetry must pass strict validation without weakening it.
    $macData['metrics']['mac']['worker_cpu_target']=90.0;
    $macData['metrics']['mac']['memory_basis']='active+wired+compressed';
    $macData['metrics']['mac']['cpu_speed_limit_pct']=100;
    $macData['metrics']['gpus'][0]['memory_kind']='shared';
    $macData['metrics']['gpus'][0]['vram_total_bytes']=1536*1024*1024;
    $macData['nonce']=bin2hex(random_bytes(16));
    $macV2=json_encode($macData,JSON_THROW_ON_ERROR);
    $registry->acceptHeartbeat($macV2,hash_hmac('sha256',$macV2,$key),$macResolver,$now);
    nodeCheck(SirusNodeRegistry::publicStatuses($dir.'/nodes.sqlite',$now) === [
        ['name'=>'gentoo-home','state'=>'online'],['name'=>'mac-research-01','state'=>'online']
    ],'Public projection includes all recorded nodes without telemetry');
    nodeCheck(SirusNodeRegistry::publicStatuses($dir.'/nodes.sqlite',$now+43201) === [
        ['name'=>'gentoo-home','state'=>'overdue'],['name'=>'mac-research-01','state'=>'overdue']
    ],'Offline nodes remain listed');
    $directory=SirusNodeRegistry::publicStatuses($dir.'/nodes.sqlite',$now,true);
    nodeCheck($directory[0]['role']==='AI and knowledge compute node','Public compute description');
    nodeCheck($directory[1]['role']==='Mac research node','Public Mac description');
    foreach ($directory as $entry) {
        nodeCheck(array_keys($entry)===['name','state','role','description'],'Directory exposes only public fields');
    }
    $controller=$data;
    $controller['node_id']='xeon-controller-01';
    $controller['nonce']=bin2hex(random_bytes(16));
    $controllerBody=json_encode($controller,JSON_THROW_ON_ERROR);
    $registry->acceptHeartbeat($controllerBody,hash_hmac('sha256',$controllerBody,$key),fn(string $id):string=>$id==='xeon-controller-01'?$key:'',$now);
    $directory=SirusNodeRegistry::publicStatuses($dir.'/nodes.sqlite',$now,true);
    nodeCheck($directory[2]['role']==='Infrastructure controller','Public controller description');
    $reported=$registry->getNode('mac-research-01',$now)['metrics'];
    nodeCheck($reported['gpus'][0]['memory_kind']==='shared' &&
              $reported['mac']['cpu_speed_limit_pct']===100,
              'Mac 0.2 signed telemetry retained');
    $macData['nonce']=bin2hex(random_bytes(16));
    $macData['metrics']['gpus'][0]['memory_kind']='unknown';
    $badGpu=json_encode($macData,JSON_THROW_ON_ERROR);
    try {
        $registry->acceptHeartbeat($badGpu,hash_hmac('sha256',$badGpu,$key),$macResolver,$now);
        throw new RuntimeException('Unknown GPU memory kind accepted');
    } catch(InvalidArgumentException $expected){}
    echo "PASS: signed node registry, replay rejection, offline detection and queued assignment\n";
} finally {
    foreach (glob($dir . '/*') ?: [] as $file) { @unlink($file); }
    @rmdir($dir);
}
