"""Controlled traditional CP object graph; observed masks and native relationships."""
import hashlib,json,math
from pathlib import Path
import numpy as np
import tifffile
from processing import require,keys,number,identifier,digest

MAP_COLUMNS=['image_id','original_label','canonical_label','compartment','cp_object_number','n_pixels','mask_sha256','object_set_id','object_type','object_uid','segmentation_version']
REL_COLUMNS=['relationship_id','parent_set','child_set','parent_object_set_id','child_object_set_id','parent_cp_object_number','child_cp_object_number','parent_object_uid','child_object_uid','assignment_method','overlap_pixels','status','reason']
COUNT_COLUMNS=['relationship_id','parent_set','child_set','parent_cp_object_number','parent_object_uid','child_count']
FILTER_COLUMNS=['filter_id','source_set','output_set','source_cp_object_number','output_cp_object_number','source_object_uid','output_object_uid','disposition','n_pixels']

def threshold(s):
    keys(s,['method','manual_threshold','units']);require(s['method'] in ('Manual','Otsu') and s['units']=='CP_input_units','Threshold must use Manual/Otsu and CP_input_units');number(s['manual_threshold'],0,1)

def validate(m,specs):
    source=m['object_source'];require(isinstance(source,dict),'object_source required');mode=source.get('mode')
    if mode=='provided_masks':keys(source,['mode']);return {'source':source,'mode':mode,'recipe_sha256':digest(source),'sets':{},'steps':[],'relations':[],'measure_sets':[]}
    keys(source,['mode','steps','relations','measure_sets']);require(mode=='segmentation','Unknown object_source mode');require('masks' not in m,'Segmentation cannot accept provided masks');require(isinstance(source['steps'],list) and 1<=len(source['steps'])<=12,'1..12 object steps required')
    versions={spec['image_version_id']:spec['image_version_id'] for spec in specs};versions.update({spec.get('ref'):spec['image_version_id'] for spec in specs if spec.get('ref')});images={spec['image_version_id']:spec['cp_image_name'] for spec in specs};images.update({spec.get('ref'):spec['cp_image_name'] for spec in specs if spec.get('ref')});sets={};steps=[];native_pairs=set()
    for i,step in enumerate(source['steps']):
        identifier(step.get('id'));alias=step['id'];require(alias not in sets,'Object set overwrite');op=step.get('op');s=step.get('settings');require(isinstance(s,dict),'Object settings required');parents=[];image=None;removed=None
        if op=='primary':
            keys(step,['id','op','image','settings']);keys(s,['diameter_min','diameter_max','exclude_size','exclude_border','unclump','watershed','threshold']);number(s['diameter_min'],1,1024,True);number(s['diameter_max'],s['diameter_min'],1024,True);require(type(s['exclude_size']) is bool and type(s['exclude_border']) is bool,'Primary bool settings required');require(s['unclump'] in ('None','Intensity','Shape') and s['watershed'] in ('None','Intensity','Shape','Propagate'),'Unsupported declump mode');threshold(s['threshold']);image=step['image'];kind='primary_candidate'
        elif op=='secondary':
            keys(step,['id','op','parent','image','settings']);keys(s,['method','distance','regularization','fill_holes','threshold']);require(step['parent'] in sets,'Missing/forward parent object set');parents=[step['parent']];require(s['method'] in ('Distance - N','Propagation','Watershed - Gradient','Watershed - Image'),'Unsupported Secondary method');number(s['distance'],1,256,True);number(s['regularization'],0,1000);require(type(s['fill_holes']) is bool,'fill_holes bool required');threshold(s['threshold']);image=step['image'];kind='nuclear_expansion_proxy' if s['method']=='Distance - N' else 'secondary_candidate_proxy'
        elif op=='tertiary':
            keys(step,['id','op','primary','secondary','settings']);keys(s,['shrink_primary']);require(s['shrink_primary'] is False,'Tertiary requires exact subtraction shrink_primary=False');parents=[step['primary'],step['secondary']];require(all(p in sets for p in parents),'Missing/forward tertiary parent');kind='cytoplasm_proxy'
        elif op=='area_filter':
            keys(step,['id','op','input','settings']);keys(s,['minimum','maximum']);require(step['input'] in sets,'Missing/forward filter input');number(s['minimum'],0);number(s['maximum'],s['minimum']);parents=[step['input']];require(len(alias)<=56,'Filter id maximum56');removed=alias+'_removed';identifier(removed);require(removed not in sets,'Removed set overwrite');kind='filtered_'+sets[parents[0]]['object_type']
        else:raise ValueError('Unsupported object operation')
        if image is not None:require(image in images,'Unknown segmentation image version')
        desc={'id':alias,'op':op,'cp_name':'O%03d'%i,'settings':s,'image_ref':versions.get(image),'cp_image':images.get(image),'parents':parents,'object_type':kind,'proxy':True,'recipe_step':step};sets[alias]=desc;steps.append(desc)
        for parent in parents:native_pairs.add((parent,alias))
        if removed:
            desc['removed']=removed;sets[removed]=dict(desc,id=removed,cp_name='R%03d'%i,object_type='removed_'+sets[parents[0]]['object_type']);native_pairs.add((parents[0],removed))
    selected=source['measure_sets'];require(isinstance(selected,list) and selected and len(selected)<=24 and len(selected)==len(set(selected)) and all(v in sets for v in selected),'Invalid measured object sets');relations=source['relations'];require(isinstance(relations,list) and len(relations)<=24,'Too many relationships');seen=set()
    for rel in relations:
        keys(rel,['parent','child','distance']);pair=(rel['parent'],rel['child']);require(pair[0] in sets and pair[1] in sets and pair[0]!=pair[1] and pair not in seen,'Invalid duplicate relationship');require(pair not in native_pairs,'Native relationship already exists; do not overwrite it with geometric Relate');seen.add(pair);require(rel['distance'] in ('None','Centroid','Minimum','Both'),'Unsupported Relate distance')
    return {'source':source,'mode':mode,'recipe_sha256':digest(source),'sets':sets,'steps':steps,'relations':relations,'measure_sets':selected}

def set_threshold(module,s):
    t=module.threshold;t.threshold_scope.value='Global';t.global_operation.value=s['method'];t.manual_threshold.value=s['manual_threshold'];t.threshold_smoothing_scale.value=0;t.threshold_correction_factor.value=1;t.threshold_range.value=(0.,1.);t.two_class_otsu.value='Two classes';t.log_transform.value=False

def build(desc,sets):
    op=desc['op'];s=desc['settings'];name=desc['cp_name']
    if op=='primary':
        from cellprofiler.modules.identifyprimaryobjects import IdentifyPrimaryObjects
        m=IdentifyPrimaryObjects();m.x_name.value=desc['cp_image'];m.y_name.value=name;m.use_advanced.value=True;m.size_range.value=(s['diameter_min'],s['diameter_max']);m.exclude_size.value=s['exclude_size'];m.exclude_border_objects.value=s['exclude_border'];m.unclump_method.value=s['unclump'];m.watershed_method.value=s['watershed'];m.fill_holes.value='Never';m.limit_choice.value='Continue';m.maximum_object_count.value=65535;m.automatic_smoothing.value=False;m.smoothing_filter_size.value=0;m.automatic_suppression.value=False;m.maxima_suppression_size.value=2;m.low_res_maxima.value=False;set_threshold(m,s['threshold'])
    elif op=='secondary':
        from cellprofiler.modules.identifysecondaryobjects import IdentifySecondaryObjects
        m=IdentifySecondaryObjects();m.x_name.value=sets[desc['parents'][0]]['cp_name'];m.y_name.value=name;m.image_name.value=desc['cp_image'];m.method.value=s['method'];m.distance_to_dilate.value=s['distance'];m.regularization_factor.value=s['regularization'];m.wants_discard_edge.value=False;m.wants_discard_primary.value=False;m.fill_holes.value=s['fill_holes'];set_threshold(m,s['threshold'])
    elif op=='tertiary':
        from cellprofiler.modules.identifytertiaryobjects import IdentifyTertiaryObjects
        m=IdentifyTertiaryObjects();m.primary_objects_name.value=sets[desc['parents'][0]]['cp_name'];m.secondary_objects_name.value=sets[desc['parents'][1]]['cp_name'];m.subregion_objects_name.value=name;m.shrink_primary.value=False
    else:
        from cellprofiler.modules.filterobjects import FilterObjects
        m=FilterObjects();m.x_name.value=sets[desc['parents'][0]]['cp_name'];m.y_name.value=name;m.mode.value='Measurements';m.filter_choice.value='Limits';m.keep_removed_objects.value=True;m.removed_objects_name.value=sets[desc['removed']]['cp_name'];item=m.measurements[0];item.measurement.value='AreaShape_Area';item.wants_minimum.value=True;item.wants_maximum.value=True;item.min_limit.value=s['minimum'];item.max_limit.value=s['maximum']
    return m

def relate(rel,sets):
    from cellprofiler.modules.relateobjects import RelateObjects
    m=RelateObjects();m.x_name.value=sets[rel['parent']]['cp_name'];m.y_name.value=sets[rel['child']]['cp_name'];m.find_parent_child_distances.value=rel['distance'];m.wants_step_parent_distances.value=False;m.wants_per_parent_means.value=False;m.wants_child_objects_saved.value=False;return m

class Observer:
    def __init__(self,out,m,receipts,writecsv,save,mapping):
        self.out=out;self.m=m;self.plan=m['_objects'];self.writecsv=writecsv;self.savejson=save;self.mapping=mapping;self.shape=receipts['original_shape_yx'];self.folder=out/'objects';self.folder.mkdir();self.entries={};self.arrays={};self.relations=[];self.counts=[];self.filters=[];self.inputs={};self.version=hashlib.sha256((m['job_id']+'|'+m['image']['sha256']+'|'+self.plan['recipe_sha256']).encode()).hexdigest()
    def save(self):
        self.savejson(self.out/'object_sets.json',{'schema':'ep-cp-object-sets/v1','mode':self.plan['mode'],'recipe':self.plan['source'],'recipe_sha256':self.plan['recipe_sha256'],'run_version':self.version,'object_sets':list(self.entries.values()),'biological_quality':'NOT_VALIDATED'})
        self.writecsv(self.out/'object_mapping.csv',self.mapping,MAP_COLUMNS);self.writecsv(self.out/'parent_relationships.csv',self.relations,REL_COLUMNS);self.writecsv(self.out/'parent_counts.csv',self.counts,COUNT_COLUMNS);self.writecsv(self.out/'filter_mapping.csv',self.filters,FILTER_COLUMNS)
    def before(self,workspace,desc):
        if desc.get('cp_image'):
            image=workspace.image_set.get_image(desc['cp_image']);p=image.pixel_data;require(list(p.shape)==self.shape and np.isfinite(p).all() and p.min()>=0 and p.max()<=1,'SEGMENTATION_REQUIRES_FINITE_CP_INPUT_0_TO_1');require(np.all(image.mask),'Segmentation source mask domain unsupported');self.inputs[desc['id']]=p.copy()
    def uid(self,alias,number):return self.entries[alias]['object_set_id']+':'+str(number)
    def capture(self,module,workspace,desc):
        alias=desc['id'];obj=workspace.object_set.get_objects(desc['cp_name']);mask=np.asarray(obj.segmented,dtype=np.int32);ids=sorted(int(v) for v in np.unique(mask) if v);require(mask.shape==tuple(self.shape),'Segmentation object domain mismatch');require(len(ids)<=65535,'Segmentation object budget exceeded')
        filename='set-%02d'%len(self.entries);npy=self.folder/(filename+'.npy');tif=self.folder/(filename+'.tiff');np.save(str(npy),mask,allow_pickle=False);tifffile.imwrite(str(tif),mask.astype(np.int32),photometric='minisblack',metadata={'axes':'YX'})
        h=hashlib.sha256(np.ascontiguousarray(mask,dtype=np.int32).tobytes()).hexdigest();version=hashlib.sha256((self.version+'|'+alias+'|'+h).encode()).hexdigest();set_id=self.m['job_id']+'/'+alias+'/'+version
        def info(p):return {'path':str(p.relative_to(self.out)),'sha256':hashlib.sha256(p.read_bytes()).hexdigest(),'size_bytes':p.stat().st_size}
        entry={'id':alias,'object_set_id':set_id,'segmentation_version':version,'object_type':desc['object_type'],'proxy':desc.get('proxy',True),'cp_name':desc['cp_name'],'source_image_version_id':desc.get('image_ref'),'parent_sets':desc.get('parents',[]),'parent_object_set_ids':[self.entries[v]['object_set_id'] for v in desc.get('parents',[])],'input_hashes':dict([('object:'+self.entries[v]['object_set_id'],self.entries[v]['array_sha256']) for v in desc.get('parents',[])]+([('image:'+desc['image_ref'],hashlib.sha256(np.ascontiguousarray(workspace.image_set.get_image(desc['cp_image']).pixel_data).tobytes()).hexdigest())] if desc.get('cp_image') else [])),'module':module.module_name,'module_revision':module.variable_revision_number,'settings':desc['settings'],'cp_settings':[{'text':s.text,'value':str(s.value)} for s in module.settings()],'labels':info(npy),'label_tiff':info(tif),'array_sha256':h,'dtype':'int32','shape_yx':self.shape,'object_count':len(ids),'cp_declared_count':int(obj.count),'label_ids':ids,'n_pixels':int(np.count_nonzero(mask)),'provided_source':self.m.get('masks',{}).get(alias) if self.plan['mode']=='provided_masks' else None,'biological_quality':'NOT_VALIDATED'};
        if alias in self.inputs:
            source=self.inputs[alias];source_path=self.folder/(filename+'-source.tiff');tifffile.imwrite(str(source_path),source,photometric='minisblack',metadata={'axes':'YX'});source_hash=hashlib.sha256(np.ascontiguousarray(source).tobytes()).hexdigest();entry['source_image']=dict(info(source_path),image_version_id=desc['image_ref'],array_sha256=source_hash,dtype=str(source.dtype),shape_yx=list(source.shape));entry['input_hashes']['image:'+desc['image_ref']]=source_hash
        self.entries[alias]=entry;self.arrays[alias]=mask.copy();self.save()
        require(ids==list(range(1,obj.count+1)),'SPARSE_GENERATED_OBJECT_IDS_UNSUPPORTED')
        counts=dict(zip(*np.unique(mask,return_counts=True)))
        if self.plan['mode']=='segmentation':
            for number in ids:self.mapping.append({'image_id':self.m['image']['id'],'original_label':number,'canonical_label':number,'compartment':alias,'cp_object_number':number,'n_pixels':int(counts[number]),'mask_sha256':h,'object_set_id':set_id,'object_type':desc['object_type'],'object_uid':self.uid(alias,number),'segmentation_version':version})
        else:
            for row in self.mapping:
                if row['compartment']==alias:row.update(object_set_id=set_id,object_type=desc['object_type'],object_uid=self.uid(alias,row['cp_object_number']) if row['cp_object_number'] else '',segmentation_version=version)
        self.save()
    def relationship(self,workspace,parent,child,identifier,method):
        p=self.entries[parent];c=self.entries[child];measurements=workspace.measurements;values=measurements.get_current_measurement(c['cp_name'],'Parent_'+p['cp_name']);counts=measurements.get_current_measurement(p['cp_name'],'Children_'+c['cp_name']+'_Count');require(len(values)==c['cp_declared_count'] and len(counts)==p['cp_declared_count'],'Native relation dimensions mismatch')
        for number in c['label_ids']:
            assigned=int(values[number-1]);require(assigned==0 or assigned in p['label_ids'],'Parent ID not present');overlap=int(np.count_nonzero((self.arrays[child]==number)&(self.arrays[parent]==assigned))) if assigned else 0
            self.relations.append(dict(zip(REL_COLUMNS,[identifier,parent,child,p['object_set_id'],c['object_set_id'],assigned,number,self.uid(parent,assigned) if assigned else '',self.uid(child,number),method,overlap,'ASSIGNED' if assigned else 'UNASSIGNED','' if assigned else 'CP_NO_PARENT_ASSIGNMENT'])))
        for number in p['label_ids']:self.counts.append(dict(zip(COUNT_COLUMNS,[identifier,parent,child,number,self.uid(parent,number),int(counts[number-1])])))
        self.save()
    def after(self,module,workspace,desc):
        self.capture(module,workspace,desc)
        if desc['op']=='area_filter':self.capture(module,workspace,self.plan['sets'][desc['removed']])
        for parent in desc['parents']:self.relationship(workspace,parent,desc['id'],'native:'+desc['id']+':'+parent,'CP_'+module.module_name)
        if desc['op']=='area_filter':
            source=desc['parents'][0]
            self.relationship(workspace,source,desc['removed'],'native:'+desc['removed']+':'+source,'CP_FilterObjects')
            for alias,disposition in [(desc['id'],'RETAINED'),(desc['removed'],'REMOVED')]:
                values=workspace.measurements.get_current_measurement(self.entries[alias]['cp_name'],'Parent_'+self.entries[source]['cp_name'])
                for number in self.entries[alias]['label_ids']:
                    parent=int(values[number-1]);self.filters.append(dict(zip(FILTER_COLUMNS,[desc['id'],source,alias,parent,number,self.uid(source,parent),self.uid(alias,number),disposition,int(np.count_nonzero(self.arrays[alias]==number))])))
        self.save()
