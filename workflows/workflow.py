"""Bounded portable workflows. Never import CP or evaluate pipeline code."""
import ast
import hashlib
import json
import math
import re
from pathlib import Path

MAX_BYTES=262144
REVISIONS={'LoadData':6,'ConvertImageToObjects':1,'CorrectIlluminationCalculate':2,'CorrectIlluminationApply':5,'Smooth':2,'ImageMath':5,'IdentifyPrimaryObjects':15,'IdentifySecondaryObjects':10,'IdentifyTertiaryObjects':3,'RelateObjects':5,'FilterObjects':10,'MeasureTexture':7,'MeasureObjectIntensityDistribution':6,'MeasureObjectNeighbors':3,'MeasureColocalization':5,'MeasureImageQuality':6,'MeasureObjectIntensity':4,'MeasureObjectSizeShape':3,'ExportToSpreadsheet':13}
ATTRS={'module_num','svn_version','variable_revision_number','show_window','notes','batch_state','enabled','wants_pause'}
BINDINGS={('LoadData','Input data file location'):'Elsewhere...|${INPUT}',('LoadData','Name of the file'):'bindings.csv',('LoadData','Base image location'):'Default Input Folder|',('ExportToSpreadsheet','Output file location'):'Elsewhere...|${OUTPUT}'}

class Rejected(ValueError): pass
def require(ok,msg):
    if not ok: raise Rejected(msg)
def canonical(value): return json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False)
def digest(value): return hashlib.sha256(value.encode('utf-8')).hexdigest()

def bounded_json(text):
    require(type(text) is str and len(text.encode('utf-8'))<=MAX_BYTES,'JSON_SIZE_OR_TYPE')
    def pairs(items):
        d={}
        for k,v in items:
            require(k not in d,'DUPLICATE_JSON_KEY');d[k]=v
        return d
    def constant(x): raise Rejected('NONFINITE_JSON')
    try: return json.loads(text,object_pairs_hook=pairs,parse_constant=constant)
    except (RecursionError, json.JSONDecodeError) as e: raise Rejected('INVALID_JSON') from e

def schema_validate(v,s,depth=0):
    """Strict evaluator for the bundled schemas only; no refs or remote schemas."""
    require(depth<32,'SCHEMA_DEPTH')
    if 'oneOf' in s:
        matched=0
        for branch in s['oneOf']:
            try: schema_validate(v,branch,depth+1);matched+=1
            except Rejected: pass
        require(matched==1,'SCHEMA_ONEOF');return
    t=s.get('type')
    types={'object':dict,'array':list,'string':str,'integer':int,'boolean':bool,'null':type(None)}
    if t=='number':require(type(v) in (int,float) and math.isfinite(v),'SCHEMA_NUMBER')
    elif t:require(type(v) is types[t],'SCHEMA_TYPE_'+t)
    if 'const' in s:require(type(v) is type(s['const']) and v==s['const'],'SCHEMA_CONST')
    if 'enum' in s:require(any(type(v) is type(x) and v==x for x in s['enum']),'SCHEMA_ENUM')
    if type(v) is dict:
        require(set(s.get('required',[]))<=set(v),'SCHEMA_REQUIRED')
        props=s.get('properties',{})
        if s.get('additionalProperties') is False:require(set(v)<=set(props),'SCHEMA_UNKNOWN_FIELD')
        for k,x in v.items():
            if k in props:schema_validate(x,props[k],depth+1)
    if type(v) is list:
        require(s.get('minItems',0)<=len(v)<=s.get('maxItems',128),'SCHEMA_ARRAY_SIZE')
        if s.get('uniqueItems'):require(len({canonical(x) for x in v})==len(v),'SCHEMA_DUPLICATE')
        for x in v:
            if 'items' in s:schema_validate(x,s['items'],depth+1)
    if type(v) is str:
        require(s.get('minLength',0)<=len(v)<=s.get('maxLength',512),'SCHEMA_STRING_SIZE')
        require(not any(ord(c)<32 for c in v),'SCHEMA_CONTROL_CHARACTER')
        if 'pattern' in s:require(re.search(s['pattern'],v) is not None,'SCHEMA_PATTERN')
    if type(v) in (int,float):
        require(math.isfinite(v),'SCHEMA_NONFINITE')
        if 'minimum' in s:require(v>=s['minimum'],'SCHEMA_MINIMUM')
        if 'maximum' in s:require(v<=s['maximum'],'SCHEMA_MAXIMUM')
        if 'exclusiveMinimum' in s:require(v>s['exclusiveMinimum'],'SCHEMA_EXCLUSIVE_MINIMUM')

def validate_recipe(recipe):
    schema=json.loads(Path(__file__).with_name('workflow_schema.json').read_text())
    require(len(canonical(recipe).encode())<=MAX_BYTES,'RECIPE_SIZE');schema_validate(recipe,schema)
    images={'raw:'+x for x in recipe['input_channels']}
    processing=recipe['processing']
    if processing:
        for step in processing['steps']:
            refs=[step[k] for k in ('input','illumination') if k in step]
            refs += [p['image'] for p in step.get('inputs',[])]
            require(all(x in images for x in refs),'UNKNOWN_OR_FORWARD_IMAGE')
            require(step['id'] not in images,'IMAGE_OVERWRITE');images.add(step['id'])
        selected=set();channel_ids=set(recipe['input_channels'])
        for output in processing['measure_outputs']:
            require(output['step_id'] in images and not output['step_id'].startswith('raw:'),'INVALID_MEASURE_OUTPUT')
            require(output['step_id'] not in selected and output['channel_id'] not in channel_ids,'DUPLICATE_MEASURE_OUTPUT')
            selected.add(output['step_id']);channel_ids.add(output['channel_id'])
    source=recipe['object_source'];objects=set(recipe['provided_objects'])
    if source['mode']=='segmentation':
        require(not objects,'SEGMENTATION_WITH_PROVIDED_OBJECTS')
        for step in source['steps']:
            if 'image' in step:require(step['image'] in images,'UNKNOWN_SEGMENTATION_IMAGE')
            for k in ('parent','primary','secondary','input'):
                if k in step:require(step[k] in objects,'UNKNOWN_OR_FORWARD_OBJECT')
            require(step['id'] not in objects,'OBJECT_OVERWRITE');objects.add(step['id'])
            if step['op']=='area_filter':
                require(step['id']+'_removed' not in objects,'OBJECT_OVERWRITE');objects.add(step['id']+'_removed')
        for rel in source['relations']:require(rel['parent'] in objects and rel['child'] in objects,'UNKNOWN_RELATION_OBJECT')
        require(set(source['measure_sets'])<=objects,'UNKNOWN_MEASURE_SET')
    else:require(bool(objects),'NO_PROVIDED_OBJECTS')
    for step in recipe['advanced']:
        require(set(step.get('images',[]))<=images,'UNKNOWN_ADVANCED_IMAGE')
        require(set(step.get('objects',[]))<=objects,'UNKNOWN_ADVANCED_OBJECT')
        if 'neighbors' in step:require(step['neighbors'] in objects,'UNKNOWN_NEIGHBOR_OBJECT')
    return bounded_json(canonical(recipe))

def literal(text):
    require(len(text)<=2048,'ATTRIBUTE_TOO_LONG')
    try: node=ast.parse(text,mode='eval')
    except SyntaxError as e:raise Rejected('ATTRIBUTE_SYNTAX') from e
    require(sum(1 for _ in ast.walk(node))<=128,'ATTRIBUTE_COMPLEXITY')
    require(all(isinstance(n,(ast.Expression,ast.Constant,ast.List,ast.Load)) for n in ast.walk(node)),'UNSAFE_ATTRIBUTE_EXPRESSION')
    value=ast.literal_eval(node)
    require(type(value) in (str,bool,int,list),'UNSUPPORTED_ATTRIBUTE_LITERAL')
    if type(value) is list:require(len(value)<=32 and all(type(x) is str for x in value),'INVALID_NOTES')
    return value

def parse_cppipe(text):
    require(type(text) is str and len(text.encode())<=MAX_BYTES,'PIPELINE_SIZE_OR_TYPE')
    require('\r' not in text and '\x00' not in text,'PIPELINE_ENCODING')
    lines=text.splitlines();require(len(lines)<=4096 and all(len(x)<=4096 for x in lines),'PIPELINE_LINE_LIMIT')
    require(lines and lines[0]=='CellProfiler Pipeline: http://www.cellprofiler.org','PIPELINE_HEADER')
    headers={};modules=[];current=None
    for line in lines[1:]:
        if not line:continue
        if line.startswith('    '):
            require(current is not None and ':' in line,'ORPHAN_SETTING')
            label,value=line[4:].split(':',1);require(label and not any(ord(c)<32 for c in label+value),'INVALID_SETTING')
            require(len(current['settings'])<512,'SETTING_LIMIT')
            key=(current['name'],label)
            if key in BINDINGS:require(value==BINDINGS[key],'EXTERNAL_BINDING_REQUIRED')
            elif key==('FilterObjects','Select the location of the rules or classifier file'):
                require(value=='Elsewhere...|','INACTIVE_RULES_LOCATION_CHANGED')
            else:require(not any(x in value for x in ('/','\\','://','${','..')),'PATH_OR_TEMPLATE_SETTING:'+current['name']+':'+label+':'+value)
            current['settings'].append([label,value]);continue
        match=re.fullmatch(r'([A-Za-z][A-Za-z0-9]+):\[(.*)\]',line)
        if match:
            name,attrs=match.groups();require(name in REVISIONS,'UNSUPPORTED_MODULE:'+name);require(len(modules)<64,'MODULE_LIMIT')
            parsed={}
            for field in attrs.split('|'):
                require(':' in field,'ATTRIBUTE_FORMAT');key,val=field.split(':',1)
                require(key in ATTRS and key not in parsed,'UNKNOWN_OR_DUPLICATE_ATTRIBUTE')
                if key=='batch_state':require(val=='array([], dtype=uint8)','NONEMPTY_OR_UNSAFE_BATCH_STATE');parsed[key]='EMPTY'
                else:parsed[key]=literal(val)
            require(set(parsed)==ATTRS,'MISSING_ATTRIBUTE')
            require(type(parsed['module_num']) is int and parsed['module_num']==len(modules)+1,'MODULE_ORDER')
            require(type(parsed['variable_revision_number']) is int and parsed['variable_revision_number']==REVISIONS[name],'UNSUPPORTED_REVISION')
            require(parsed['enabled'] is True and parsed['show_window'] is False and parsed['wants_pause'] is False,'DISABLED_OR_INTERACTIVE_MODULE')
            require(type(parsed['notes']) is list and type(parsed['svn_version']) is str,'ATTRIBUTE_TYPE')
            current={'name':name,'attributes':parsed,'settings':[]};modules.append(current);continue
        require(not modules and ':' in line,'UNRECOGNIZED_LINE')
        key,value=line.split(':',1);require(key in {'Version','DateRevision','GitHash','ModuleCount','HasImagePlaneDetails'} and key not in headers,'UNKNOWN_HEADER');headers[key]=value
    require(set(headers)=={'Version','DateRevision','GitHash','ModuleCount','HasImagePlaneDetails'},'MISSING_HEADER')
    require(headers['Version']=='5' and headers['DateRevision']=='428' and headers['HasImagePlaneDetails']=='False','UNSUPPORTED_PIPELINE_VERSION')
    require(headers['ModuleCount']==str(len(modules)) and modules,'MODULE_COUNT')
    require(modules[0]['name']=='LoadData' and modules[-1]['name']=='ExportToSpreadsheet','IO_MODULE_ORDER')
    require(sum(m['name']=='LoadData' for m in modules)==1 and sum(m['name']=='ExportToSpreadsheet' for m in modules)==1,'DUPLICATE_IO_MODULE')
    return {'headers':headers,'modules':modules}

def export_bundle(recipe,trusted_rebuild):
    recipe=validate_recipe(recipe);text=trusted_rebuild(recipe);parse_cppipe(text)
    return {'schema':'ep-cp-portable/v1','recipe':recipe,'cppipe':text,'recipe_sha256':digest(canonical(recipe)),'cppipe_sha256':digest(text),'binding_policy':'external-caller-only'}

def normalize_generated(text, trusted_locations):
    """Only server-owned export text; remove exact caller-known IO locations.

    This is not acceptance: subsequent import_bundle/trusted_rebuild is mandatory.
    Never infer or read paths from the text.
    """
    require(type(text) is str and len(text.encode())<=MAX_BYTES,'PIPELINE_SIZE_OR_TYPE')
    require(type(trusted_locations) is dict and set(trusted_locations)==set(BINDINGS),'TRUSTED_IO_BINDING_KEYS')
    module=None;lines=[]
    for line in text.splitlines():
        match=re.fullmatch(r'([A-Za-z][A-Za-z0-9]+):\[(.*)\]',line)
        if match:module=match.group(1)
        if line.startswith('    ') and ':' in line:
            label,value=line[4:].split(':',1);key=(module,label)
            if key in BINDINGS:
                require(value==trusted_locations[key],'IO_LOCATION_MISMATCH')
                line='    '+label+':'+BINDINGS[key]
        lines.append(line)
    portable='\n'.join(lines)+'\n';parse_cppipe(portable);return portable

def import_bundle(bundle,trusted_rebuild):
    if type(bundle) is str:bundle=bounded_json(bundle)
    require(type(bundle) is dict and set(bundle)=={'schema','recipe','cppipe','recipe_sha256','cppipe_sha256','binding_policy'},'BUNDLE_FIELDS')
    require(bundle['schema']=='ep-cp-portable/v1' and bundle['binding_policy']=='external-caller-only','BUNDLE_VERSION')
    recipe=validate_recipe(bundle['recipe']);actual=parse_cppipe(bundle['cppipe'])
    require(digest(canonical(recipe))==bundle['recipe_sha256'] and digest(bundle['cppipe'])==bundle['cppipe_sha256'],'BUNDLE_HASH_MISMATCH')
    expected=parse_cppipe(trusted_rebuild(recipe))
    require(actual==expected,'PIPELINE_RECIPE_SETTING_MISMATCH')
    return recipe

def save_version(root,workflow_id,recipe,parent_hash=None):
    require(type(workflow_id) is str and re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]{0,63}',workflow_id),'WORKFLOW_ID')
    root=Path(root);require(root.is_dir() and not root.is_symlink(),'STORE_ROOT')
    folder=root/workflow_id;require(not folder.is_symlink(),'STORE_SYMLINK');folder.mkdir(exist_ok=True)
    recipe=validate_recipe(recipe);version=digest(canonical(recipe))
    if parent_hash is not None:
        require(type(parent_hash) is str and re.fullmatch('[0-9a-f]{64}',parent_hash),'PARENT_HASH')
        parent=folder/(parent_hash+'.json');require(parent.is_file() and not parent.is_symlink(),'PARENT_NOT_FOUND')
        parent_record=bounded_json(parent.read_text())
        require(parent_record.get('workflow_id')==workflow_id and parent_record.get('version')==parent_hash and digest(canonical(parent_record.get('recipe')))==parent_hash,'PARENT_CONTENT_MISMATCH')
    record={'schema':'ep-cp-workflow-version/v1','workflow_id':workflow_id,'version':version,'parent_hash':parent_hash,'recipe':recipe}
    dest=folder/(version+'.json')
    with dest.open('x') as f:f.write(canonical(record)+'\n')
    return record

def clone_version(root,new_id,recipe): return save_version(root,new_id,recipe)
