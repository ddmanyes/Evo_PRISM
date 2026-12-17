"""Typed Phase2 recipe allowlist and observation of actual CP image versions."""
import hashlib,json,math,re
from pathlib import Path
import numpy as np
import tifffile

def require(v,message):
    if not v:raise ValueError(message)
def digest(recipe):return hashlib.sha256(json.dumps(recipe,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False).encode('utf-8')).hexdigest()
def keys(value,expected):require(isinstance(value,dict) and set(value)==set(expected),'Unsupported/missing recipe field; expected '+str(expected))
def number(v,lo=None,hi=None,integer=False):
    require(type(v) is (int if integer else type(v)) and type(v) in ((int,) if integer else (int,float)) and math.isfinite(v),'Finite numeric setting required')
    require((lo is None or v>=lo) and (hi is None or v<=hi),'Setting outside allowed range');return v
def identifier(v):require(isinstance(v,str) and re.fullmatch('[A-Za-z][A-Za-z0-9_-]{0,63}',v),'Invalid recipe identifier')
def units(base,factor):return {'powers':{k:v for k,v in sorted(base.items()) if v},'cp_to_declared_multiplier':factor}
def combine(a,b,divide=False):
    powers=dict(a['powers'])
    for key,value in b['powers'].items():powers[key]=powers.get(key,0)+(-value if divide else value)
    factor=a['cp_to_declared_multiplier']/b['cp_to_declared_multiplier'] if divide else a['cp_to_declared_multiplier']*b['cp_to_declared_multiplier']
    require(math.isfinite(factor) and factor>0,'Invalid derived unit multiplier');return units(powers,factor)
def unit_label(unit):
    return '*'.join(k if v==1 else k+'^'+str(v) for k,v in unit['powers'].items()) or 'dimensionless'

def validate(m,arrays,receipts):
    recipe=m['processing'];keys(recipe,['schema','steps','measure_outputs']);require(recipe['schema']=='ep-cp-processing/v1','Unsupported processing schema')
    require(isinstance(recipe['steps'],list) and 1<=len(recipe['steps'])<=32,'1..32 processing steps required');require(isinstance(recipe['measure_outputs'],list) and 1<=len(recipe['measure_outputs'])<=32,'1..32 processed outputs required')
    require(not any(v[1] for v in receipts['padding_yx']),'Processing on singleton dimensions unsupported; no hidden padded-domain filtering')
    known={};versions=[];steps=[]
    for i,ch in enumerate(m['channels']):
        scale={'uint8':255.,'uint16':65535.}.get(str(arrays['Ch%03d'%i].dtype),1.);ref='raw:'+ch['id']
        descriptor={'ref':ref,'image_version_id':ref,'cp_image_name':'Ch%03d'%i,'track':'raw','channel_id':ch['id'],'marker':ch['marker'],'source_state':ch['source_state'],'unit':units({ch['unit']:1},scale),'parent_image_ids':[],'op':'LoadData','settings':{'rescale':False}}
        require(ref not in known,'Duplicate raw ref');known[ref]=descriptor;versions.append(descriptor)
    def lookup(ref):require(isinstance(ref,str) and ref in known,'Unknown/forward/cyclic image reference');return known[ref]
    for i,step in enumerate(recipe['steps']):
        require(isinstance(step,dict),'Step object required');op=step.get('op');identifier(step.get('id'));require(step['id'] not in known,'Step ID overwrite')
        s=step.get('settings');require(isinstance(s,dict),'Step settings required')
        if op=='illumination_calculate':
            keys(step,['id','op','input','settings']);keys(s,['intensity_choice','rescale_option','smoothing_method','size_of_smoothing_filter','block_size']);parents=[lookup(step['input'])]
            require(s['intensity_choice'] in ('Regular','Background') and s['rescale_option'] in ('No','Yes','Median'),'Unsupported illumination mode')
            require(s['smoothing_method'] in ('No smoothing','Gaussian Filter','Median Filter','Smooth to Average'),'Unsupported illumination smoothing');number(s['size_of_smoothing_filter'],1,255,True);number(s['block_size'],1,512,True)
            unit=parents[0]['unit'] if s['rescale_option']=='No' else units({},1.)
        elif op=='illumination_apply':
            keys(step,['id','op','input','illumination','settings']);keys(s,['method']);require(s['method']=='Divide','Apply Subtract intrinsically clips negative; use ImageMath Subtract');parents=[lookup(step['input']),lookup(step['illumination'])];unit=combine(parents[0]['unit'],parents[1]['unit'],True)
        elif op=='smooth':
            keys(step,['id','op','input','settings']);keys(s,['method','object_size']);require(s['method'] in ('Gaussian Filter','Median Filter','Circular Average Filter','Smooth to Average'),'Unsupported Smooth method');number(s['object_size'],1e-12,255);parents=[lookup(step['input'])];unit=parents[0]['unit']
        elif op=='image_math':
            keys(step,['id','op','inputs','settings']);keys(s,['operation']);require(isinstance(step['inputs'],list) and len(step['inputs'])==2,'ImageMath requires two operands');parents=[]
            for operand in step['inputs']:keys(operand,['image','factor']);number(operand['factor']);parents.append(lookup(operand['image']))
            operation=s['operation'];require(operation in ('Add','Subtract','Multiply','Divide','Average','Absolute Difference'),'Unsupported ImageMath operation')
            if operation in ('Add','Subtract','Average','Absolute Difference'):
                require(parents[0]['unit']==parents[1]['unit'],'Additive operands require identical derived units and CP scale');unit=parents[0]['unit']
                if operation=='Average':require(sum(v['factor'] for v in step['inputs'])!=0,'Average factor denominator is zero')
            else:unit=combine(parents[0]['unit'],parents[1]['unit'],operation=='Divide')
        else:raise ValueError('Unsupported processing operation')
        descriptor={'ref':step['id'],'image_version_id':'step:'+step['id'],'cp_image_name':'P%03d'%i,'track':'processed','channel_id':None,'marker':parents[0]['marker'] if len(parents)==1 else 'derived:'+step['id'],'source_state':'processed','unit':unit,'parent_image_ids':[p['image_version_id'] for p in parents],'parent_cp_names':[p['cp_image_name'] for p in parents],'op':op,'settings':dict(s),'recipe_step':step}
        known[step['id']]=descriptor;steps.append(descriptor);versions.append(descriptor)
    outputs=[];channel_ids={c['id'] for c in m['channels']};seen=set();selected_steps=set()
    for selection in recipe['measure_outputs']:
        keys(selection,['step_id','channel_id']);identifier(selection['channel_id']);require(selection['step_id'] in known and not selection['step_id'].startswith('raw:'),'Processed output must reference a step');require(selection['channel_id'] not in channel_ids and selection['channel_id'] not in seen,'Duplicate measured channel id');require(selection['step_id'] not in selected_steps,'Duplicate measured step id');selected_steps.add(selection['step_id']);seen.add(selection['channel_id']);known[selection['step_id']]['channel_id']=selection['channel_id'];desc=dict(known[selection['step_id']]);desc['channel_id']=selection['channel_id'];outputs.append(desc)
    return {'recipe':recipe,'recipe_sha256':digest(recipe),'versions':versions,'steps':steps,'measure_specs':versions[:len(m['channels'])]+outputs}

def build(desc):
    op=desc['op'];s=desc['settings'];name=desc['cp_image_name'];parents=desc['parent_cp_names']
    if op=='illumination_calculate':
        from cellprofiler.modules.correctilluminationcalculate import CorrectIlluminationCalculate
        m=CorrectIlluminationCalculate();m.image_name.value=parents[0];m.illumination_image_name.value=name;m.each_or_all.value='Each';m.intensity_choice.value=s['intensity_choice'];m.rescale_option.value=s['rescale_option'];m.block_size.value=s['block_size'];m.dilate_objects.value=False;m.smoothing_method.value=s['smoothing_method'];m.automatic_object_width.value='Manually';m.size_of_smoothing_filter.value=s['size_of_smoothing_filter'];m.save_average_image.value=False;m.save_dilated_image.value=False
    elif op=='illumination_apply':
        from cellprofiler.modules.correctilluminationapply import CorrectIlluminationApply
        m=CorrectIlluminationApply();item=m.images[0];item.image_name.value=parents[0];item.corrected_image_name.value=name;item.illum_correct_function_image_name.value=parents[1];item.divide_or_subtract.value='Divide';m.truncate_low.value=False;m.truncate_high.value=False
    elif op=='smooth':
        from cellprofiler.modules.smooth import Smooth
        m=Smooth();m.image_name.value=parents[0];m.filtered_image_name.value=name;m.smoothing_method.value=s['method'];m.wants_automatic_object_size.value=False;m.object_size.value=s['object_size'];m.clip.value=False
    else:
        from cellprofiler.modules.imagemath import ImageMath
        m=ImageMath();m.operation.value=s['operation'];m.output_image_name.value=name;m.exponent.value=1;m.after_factor.value=1;m.addend.value=0;m.truncate_low.value=False;m.truncate_high.value=False;m.replace_nan.value=False;m.ignore_mask.value=False
        for item,parent,operand in zip(m.images,parents,desc['recipe_step']['inputs']):item.image_or_measurement.value='Image';item.image_name.value=parent;item.factor.value=operand['factor']
    return m

class Observer:
    def __init__(self,out,m,receipts):
        self.out=out;self.plan=m['_phase2'];self.shape=receipts['original_shape_yx'];self.versions=[];self.normalizations={};self.folder=out/'intermediates';self.folder.mkdir();self.recipe=self.plan['recipe'];self.m=m
    def save(self):
        p=self.out/'processing.json';p.write_text(json.dumps({'schema':'ep-cp-processing-output/v1','recipe_sha256':self.plan['recipe_sha256'],'recipe':self.recipe,'image_versions':self.versions},indent=2,sort_keys=True,allow_nan=False)+'\n')
    def before(self,module,workspace,desc):
        parents=[workspace.image_set.get_image(name).pixel_data for name in desc['parent_cp_names']];op=desc['op']
        if op=='illumination_calculate':
            require(np.all(parents[0]>=0),'Illumination Calculate does not accept signed processed input in this subset')
            if desc['settings']['rescale_option']!='No':require(np.any(parents[0]>0),'Illumination normalization has no positive reference')
            original=module.apply_scaling
            def audit_scale(image,orig_image=None):
                pixel=image.pixel_data;positive=np.sort(pixel[pixel>0]);s=desc['settings']['rescale_option'];divisor=1.;floor=0
                if s!='No':
                    require(len(positive)>0,'Illumination normalization has no positive smoothed reference');index=int(len(positive)*.02) if s=='Yes' else int(len(positive)/2);divisor=float(positive[index]);floor=int(np.count_nonzero(pixel<divisor)) if s=='Yes' else 0
                pre=self.folder/(desc['cp_image_name']+'-pre-rescale.tiff');tifffile.imwrite(str(pre),pixel,photometric='minisblack',metadata={'axes':'YX'})
                self.normalizations[desc['ref']]={'rescale_option':s,'reference_divisor_cp_units':divisor,'intrinsic_robust_floor_pixels':floor,'pre_rescale_file':{'path':str(pre.relative_to(self.out)),'sha256':hashlib.sha256(pre.read_bytes()).hexdigest(),'size_bytes':pre.stat().st_size},'normalization_reference':'sorted strictly positive values; Yes rank floor(n*.02), Median rank floor(n/2)'}
                return original(image,orig_image)
            module.apply_scaling=audit_scale
        if op=='illumination_apply':require(np.all(parents[1]>0),'ZERO_OR_NEGATIVE_ILLUMINATION_DENOMINATOR')
        if op=='image_math' and desc['settings']['operation']=='Divide':require(np.all(parents[1]*desc['recipe_step']['inputs'][1]['factor']!=0),'ZERO_MATH_DENOMINATOR')
    def capture(self,module,workspace,desc):
        image=workspace.image_set.get_image(desc['cp_image_name']);pixels=image.pixel_data;mask=image.mask;crop=image.crop_mask if image.has_crop_mask else None
        index=len(self.versions);path=self.folder/('v%03d.tiff'%index);tifffile.imwrite(str(path),pixels,photometric='minisblack',metadata={'axes':'YX'});mp=self.folder/('v%03d-mask.npy'%index);np.save(str(mp),mask,allow_pickle=False)
        def file_info(p):return {'path':str(p.relative_to(self.out)),'sha256':hashlib.sha256(p.read_bytes()).hexdigest(),'size_bytes':p.stat().st_size}
        stats={'total':int(pixels.size),'finite':int(np.count_nonzero(np.isfinite(pixels))),'nonfinite':int(np.count_nonzero(~np.isfinite(pixels))),'negative':int(np.count_nonzero(pixels<0)),'above_one':int(np.count_nonzero(pixels>1)),'masked':int(np.count_nonzero(~mask))}
        previous={v['image_version_id']:v for v in self.versions};version={'image_version_id':desc['image_version_id'],'track':desc['track'],'channel_id':desc['channel_id'],'cp_image_name':desc['cp_image_name'],'parent_image_ids':desc['parent_image_ids'],'operation':desc['op'],'cp_module':module.module_name,'module_revision':module.variable_revision_number,'settings':desc['settings'],'cp_settings':[{'text':setting.text,'value':str(setting.value)} for setting in module.settings()],'input_hashes':{ref:previous[ref]['array_sha256'] for ref in desc['parent_image_ids']},'file':file_info(path),'array_sha256':hashlib.sha256(np.ascontiguousarray(pixels).tobytes()).hexdigest(),'axes':'YX','shape_yx':list(pixels.shape),'dtype':str(pixels.dtype),'mask':dict(file_info(mp),valid_pixels=int(np.count_nonzero(mask)),total_pixels=int(mask.size)),'intensity_unit':desc['unit'],'statistics':stats,'intrinsic_behavior':self.normalizations.get(desc['ref'],{}),'roi_origin_yx':self.m['image']['roi_origin_yx'],'pixel_size_um_yx':self.m['image'].get('pixel_size_um_yx')}
        if desc['track']=='raw':version['input_hashes']={'staged_source_file':self.m['image']['sha256']}
        if crop is not None:
            cp=self.folder/('v%03d-crop-mask.npy'%index);np.save(str(cp),crop,allow_pickle=False);version['crop_mask']=dict(file_info(cp),**{'shape':list(crop.shape),'false_pixels':int(np.count_nonzero(~crop)),'array_sha256':hashlib.sha256(np.ascontiguousarray(crop).tobytes()).hexdigest()})
        self.versions.append(version);self.save()
        require(list(pixels.shape)==self.shape and mask.shape==pixels.shape and bool(np.all(mask)) and (crop is None or crop.shape==pixels.shape and bool(np.all(crop))),'UNSUPPORTED_MASK_DOMAIN')
        require(stats['nonfinite']==0,'NONFINITE_PROCESSED_IMAGE')
