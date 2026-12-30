const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const source = fs.readFileSync(path.join(__dirname, '../tools/static/wizard/app.js'), 'utf8');
const html = fs.readFileSync(path.join(__dirname, '../tools/templates/wizard.html'), 'utf8');
assert.equal((html.match(/id="cfg_demand_engine"/g) || []).length, 0);
assert.equal((html.match(/id="legacyMacroHeader"/g) || []).length, 0);
assert.equal((html.match(/id="legacyConapoPanel"/g) || []).length, 0);
assert.equal((html.match(/id="cohort_fps_badge"/g) || []).length, 0);


function harness() {
  const controls = new Map();
  const add = (id, value = '') => {
    const element = {value, checked:false, disabled:false, textContent:'', innerText:'',
      classList:{add(){}, remove(){}, contains(){return true;}}, setAttribute(){},
      options:[], appendChild(option){this.options.push(option);}};
    controls.set(id, element); return element;
  };
  for (const id of ['cfg_residential_placement','cfg_residential_employment',
    'cfg_workplace_employment','cfg_demographic_reference','cfg_eic_indicators','cfg_eic_persons',
    'cfg_conapo_source_year','cfg_cohort_count','conapoYearSelect','demandEngineStatus',
    'btnAutoConapo','btnReplaceConapo','employmentCoverage','workplaceCoverage',
    'cfg_routing_speed_multiplier','cfg_routing_speed_range','val_routing_speed_multiplier',
    'btn_speed_preset_100','btn_speed_preset_085','btn_speed_preset_070','btn_speed_preset_055',
    'btnStartBuild','buildProgressBar','buildStepLabel','buildPercentLabel','buildStatusText','buildStatusBadge']) add(id);
  add('chkSkipMap').checked=true;
  controls.get('cfg_routing_speed_multiplier').value='0.70';
  controls.get('cfg_routing_speed_range').value='0.70';
  [-90,20,-89,22].forEach((value,i)=>add(`cfg_bbox_${i}`,String(value)));
  const saved = [], drafts = new Map(), notices = [];
  const context = {document:{getElementById:id=>controls.get(id)||null, createElement:()=>({})},
    currentCityFile:'a.yaml', cityData:{city:{bbox:[-90,20,-89,22], residential_placement:'legacy'},
      macroeconomics:{projection_year:2026,residential_employment:'legacy',workplace_employment:'ce_bounded',
        min_pop_size:50,target_pop_size:50,max_pop_size:50},
      pois:[{id:'AIR_keep',jobs:100}], isolated_zones:[{id:'island'}],exclusion_zones:[{id:'water'}]},
    window:{}, densityLoadedCityFile:null, activeEditingPoiIndex:-1, isBboxLocked:false,
    buildCacheData:null, syncModularCheckboxes(){},
    autoSaveTimer:null, citySaveChain:Promise.resolve(), AbortSignal:{timeout(){}},
    setTimeout(){return 1;},clearTimeout(){}, localStorage:{setItem:(key,value)=>drafts.set(key,value),removeItem:key=>drafts.delete(key)},
    wizardLifecycle:{canSave:()=>true}, cancelConapoRequest(){},updateWorkplaceSourceStatus(){},updateDemandMethodsSummary(){},
    updateCohortTelemetry(){}, hideDraftBanner(){},renderPoiList(){},renderPoiMarkersOnMap(){},
    lucide:{createIcons(){}},refreshDataStatus(){context.refreshes=(context.refreshes||0)+1;},
    showToast:message=>notices.push(message),appendTerminalLog(){},workplaceSourceStatus:()=>'',
    refreshWorkplaceSourceStatus:async()=>({}),
    fetchStartupJson:async()=>({denue:{status:'ok'},cpv:{status:'ok'},marco:{status:'ok'},eic:{status:'ok'}}),
    fetch:async(url,options)=>{
      const body=JSON.parse(options.body); saved.push({url,body});
      return {ok:true,json:async()=>({status:'ok',demographic_reference:body.macroeconomics?.demographic_reference})};
    }};
  vm.createContext(context);
  for (const name of ['selectedDemandEngine','updateDemandEngineControls','syncDemandEngineFields',
    'normalizeRoutingSpeedMultiplier','updateRoutingSpeedPreview','onRoutingSpeedChanged','setRoutingSpeedPreset',
    'syncStateFromInputs','syncCohortCount','syncActivePoiFromEditor','triggerAutoSave','saveCurrentCity','startBuild']) {
    const match=source.match(new RegExp('    (?:async )?function '+name+'\\(.*?\\n    }','s'));
    assert.ok(match,name);vm.runInContext(match[0],context);
  }
  // Ensure toggle helper on classList works in mock harness.
  for (const el of controls.values()) {
    el.classList = {
      _set: new Set(),
      add(...cs){cs.forEach(c=>this._set.add(c));},
      remove(...cs){cs.forEach(c=>this._set.delete(c));},
      toggle(c, force){ if (force===undefined) { if (this._set.has(c)) this._set.delete(c); else this._set.add(c); } else if (force) this._set.add(c); else this._set.delete(c); },
      contains(c){ return this._set.has(c); }
    };
  }
  context.syncDemandEngineFields();
  return {context,controls,saved,drafts,notices};
}

(async()=>{
  let h=harness(); const original=JSON.parse(JSON.stringify(h.context.cityData));
  assert.equal(h.context.selectedDemandEngine(),'v2');
  h.context.syncStateFromInputs();
  assert.equal(h.context.cityData.demand.engine,'v2');
  assert.equal(h.context.cityData.demand.target_year,2025);
  assert.equal(h.context.cityData.city.residential_placement,'official_blocks');
  assert.equal(h.context.cityData.macroeconomics.workplace_employment,'auto');
  assert.equal(h.context.cityData.macroeconomics.residential_employment,'census_employed');
  assert.equal(h.context.cityData.routing.driving_speed_multiplier,0.7);
  for (const field of ['pois','isolated_zones','exclusion_zones']) assert.deepEqual(JSON.parse(JSON.stringify(h.context.cityData[field])),original[field]);
  assert.deepEqual(Array.from(h.context.cityData.city.bbox),original.city.bbox);
  assert.equal(h.controls.get('cfg_workplace_employment').disabled,true);
  // Routing speed normalization & presets
  assert.equal(h.context.normalizeRoutingSpeedMultiplier('abc'),1.0);
  assert.equal(h.context.normalizeRoutingSpeedMultiplier(0.1),0.25);
  assert.equal(h.context.normalizeRoutingSpeedMultiplier(3.5),2.5);
  h.context.setRoutingSpeedPreset(0.85);
  assert.equal(h.context.cityData.routing.driving_speed_multiplier,0.85);
  assert.equal(h.controls.get('cfg_routing_speed_multiplier').value,'0.85');
  assert.match(h.controls.get('val_routing_speed_multiplier').innerText,/0\.85× vel · ×1\.18 tiempo · ~34 km\/h ref\./);
  // Missing EIC blocks start before any build request, with actionable feedback.
  h=harness();
  h.context.fetchStartupJson=async()=>({denue:{status:'ok'},cpv:{status:'ok'},marco:{status:'ok'},eic:{status:'missing'}});
  await h.context.startBuild();assert.equal(h.saved.some(r=>r.url==='/api/build/start'),false);
  assert.match(h.notices.at(-1),/EIC 2025.*Preparar descargas/);
  assert.equal(h.context.cityData.demand.engine,'v2');
  h.context.fetchStartupJson=async()=>({denue:{status:'ok'},cpv:{status:'ok'},marco:{status:'ok'},eic:{status:'ok'}});
  h.context.cityData.pois.push({id:'UNI_Draft',jobs:null});
  const requestsBeforeDraft = h.saved.length;
  await h.context.startBuild();
  assert.equal(h.saved.length,requestsBeforeDraft);
  assert.match(h.notices.at(-1),/Demanda pendiente en 1 POI/);
  h.context.cityData.pois.at(-1).jobs = 500;
  await h.context.startBuild();assert.equal(h.saved.at(-1).url,'/api/build/start');assert.equal(h.saved.at(-1).body.file,'a.yaml');
  console.log('Demand v2 enforcement, routing speed multiplier, preserved map settings, and build preflight: PASS');
})().catch(error=>{console.error(error);process.exitCode=1;});
