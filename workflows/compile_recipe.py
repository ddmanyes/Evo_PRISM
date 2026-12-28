"""Trusted CP-side compiler: build/dump only, never load or run supplied cppipe."""
import io
import sys
from pathlib import Path
from workflow import validate_recipe, require, canonical, bounded_json, parse_cppipe

def compile_recipe(recipe):
    recipe=validate_recipe(recipe)
    require(not recipe['advanced'],'UNSUPPORTED_COMPILER_ADVANCED')
    require(recipe['measurements']['shape'] or recipe['measurements']['intensity'],'NO_MEASUREMENTS')
    import cellprofiler_core.preferences as prefs
    import cellprofiler
    require(cellprofiler.__version__=='4.2.8','UNSUPPORTED_CP_RUNTIME')
    prefs.set_headless()
    from cellprofiler_core.pipeline import Pipeline
    from cellprofiler_core.modules.loaddata import LoadData
    from cellprofiler.modules.convertimagetoobjects import ConvertImageToObjects
    from cellprofiler.modules.measureobjectintensity import MeasureObjectIntensity
    from cellprofiler.modules.measureobjectsizeshape import MeasureObjectSizeShape
    import processing
    import segmentation
    from types import SimpleNamespace
    from cellprofiler.modules.exporttospreadsheet import ExportToSpreadsheet
    image_map={'raw:'+key:'Ch%03d'%i for i,key in enumerate(recipe['input_channels'])}
    object_map={key:'Obj%03d'%i for i,key in enumerate(recipe['provided_objects'])}
    load=LoadData();load.csv_directory.value='Elsewhere...|${INPUT}';load.csv_file_name.value='bindings.csv';load.wants_images.value=True;load.rescale.value=False
    modules=[load]
    for name in object_map.values():
        m=ConvertImageToObjects();m.x_name.value=name+'Labels';m.y_name.value=name;m.cast_to_bool.value=False;m.preserve_labels.value=True;modules.append(m)
    measured=list(image_map.values())
    # Symbolic common raw CP input scale=1, NOT a data/reader validation.
    # Runtime independently verifies actual dtype, scale, denominator, domain and units.
    manifest={'channels':[{'id':key,'marker':key,'source_state':'raw','unit':'ADU'} for key in recipe['input_channels']]}
    specs=[{'ref':ref,'image_version_id':ref,'cp_image_name':name} for ref,name in image_map.items()]
    if recipe['processing']:
        manifest['processing']=recipe['processing']
        symbolic={name:SimpleNamespace(dtype='float64') for name in image_map.values()}
        plan=processing.validate(manifest,symbolic,{'padding_yx':[(0,0),(0,0)]})
        for desc in plan['steps']:
            modules.append(processing.build(desc));image_map[desc['ref']]=desc['cp_image_name']
        measured=[desc['cp_image_name'] for desc in plan['measure_specs']]
        specs=plan['versions']
    already_shaped=set()
    if recipe['object_source']['mode']=='segmentation':
        manifest['object_source']=recipe['object_source'];plan=segmentation.validate(manifest,specs)
        object_map={alias:plan['sets'][alias]['cp_name'] for alias in plan['measure_sets']}
        for desc in plan['steps']:
            if desc['op']=='area_filter':
                source=plan['sets'][desc['parents'][0]]['cp_name']
                if source not in already_shaped:
                    m=MeasureObjectSizeShape();m.objects_list.value=source;m.calculate_zernikes.value=False;m.calculate_advanced.value=False;modules.append(m);already_shaped.add(source)
            modules.append(segmentation.build(desc,plan['sets']))
        for relation in plan['relations']:modules.append(segmentation.relate(relation,plan['sets']))
    if recipe['measurements']['intensity']:
        # CP emits native family; selected logical metrics remain recipe metadata for normalization.
        m=MeasureObjectIntensity();m.images_list.value=', '.join(measured);m.objects_list.value=', '.join(object_map.values());modules.append(m)
    if recipe['measurements']['shape'] and set(object_map.values())-already_shaped:
        m=MeasureObjectSizeShape();m.objects_list.value=', '.join(v for v in object_map.values() if v not in already_shaped);m.calculate_zernikes.value=False;m.calculate_advanced.value=False;modules.append(m)
    m=ExportToSpreadsheet();m.directory.value='Elsewhere...|${OUTPUT}';m.wants_prefix.value=False;m.wants_everything.value=True;m.wants_overwrite_without_warning.value=False;modules.append(m)
    pipe=Pipeline()
    for i,m in enumerate(modules,1):m.set_module_num(i);m.show_window=False;pipe.add_module(m)
    out=io.StringIO();pipe.dump(out,save_image_plane_details=False);text=out.getvalue();parse_cppipe(text)
    return text

def binding_contract(recipe):
    recipe=validate_recipe(recipe)
    objects={key:'Obj%03d'%i for i,key in enumerate(recipe['provided_objects'])}
    if recipe['object_source']['mode']=='segmentation':
        objects={s['id']:'O%03d'%i for i,s in enumerate(recipe['object_source']['steps'])}
        objects.update({s['id']+'_removed':'R%03d'%i for i,s in enumerate(recipe['object_source']['steps']) if s['op']=='area_filter'})
    return {'images':{'raw:'+key:'Ch%03d'%i for i,key in enumerate(recipe['input_channels'])},
            'processed_images':{s['id']:'P%03d'%i for i,s in enumerate((recipe['processing'] or {}).get('steps',[]))},
            'label_images':{key:'Obj%03dLabels'%i for i,key in enumerate(recipe['provided_objects'])},'objects':objects,
            'policy':'caller supplies data only after ownership/hash/axes/scale validation; no path in recipe; compile does not validate runtime pixel domain or denominator'}

if __name__=='__main__':
    require(len(sys.argv)==3,'usage compile_recipe.py trusted-input.json output.cppipe')
    # File arguments belong to the trusted job launcher, not recipe/bundle fields.
    recipe=bounded_json(Path(sys.argv[1]).read_text());text=compile_recipe(recipe)
    with Path(sys.argv[2]).open('x') as f:f.write(text)
