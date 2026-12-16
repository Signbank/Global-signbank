import re
import datetime as DT
from pathlib import Path

from django import forms
from django.db.models.functions import Concat
from django.core.exceptions import ObjectDoesNotExist, MultipleObjectsReturned
from django.db.models import Q, Count, CharField, TextField, Value as V
from django.db.models.fields import BooleanField
from django.utils.translation import gettext, gettext_lazy as _

from tagging.models import TaggedItem, Tag

from signbank.settings.base import EARLIEST_GLOSS_CREATION_DATE, DATE_FORMAT
from signbank.settings.server_specific import (USE_REGULAR_EXPRESSIONS, WRITABLE_FOLDER,
                                               GLOSS_LIST_DISPLAY_FIELDS, SEARCH_BY, HANDEDNESS_ARTICULATION_FIELDS, HANDSHAPE_ETYMOLOGY_FIELDS)
from signbank.video.models import GlossVideo, GlossVideoNME
from signbank.dictionary.models import (Language, SignLanguage, Dialect, Gloss, PhonologicalVariation, Morpheme, GlossSense, ExampleSentence,
                                        Definition, FieldChoice, Handshape, SemanticField, DerivationHistory,
                                        AnnotatedGloss, OtherMedia, RelationToForeignSign, Relation,
                                        AnnotatedSentenceTranslation, ExampleSentenceTranslation,
                                        BlendMorphology, MorphologyDefinition, SimultaneousMorphologyDefinition)
from signbank.dictionary.forms import GlossSearchForm, SentenceForm, PhonologicalVariationFilter
from signbank.dictionary.field_choices import fields_to_fieldcategory_dict
from signbank.dictionary.translate_choice_list import choicelist_queryset_to_translated_dict, \
    machine_value_to_translated_human_value
from signbank.tools import get_dataset_languages, get_multiselect_fieldnames, get_available_url_parameters_for_template
from signbank.dictionary.context_data import get_selected_datasets


def list_to_query(query_list):
    # this ANDs together the individual Q elements in the query_list
    if not query_list:
        #query_list argument to list_to_query is empty
        return Q()
    if len(query_list) == 1:
        return query_list[0]

    # here the recursive call is only done if the rest of the list is not empty
    rest_of_query_list = query_list[1:]
    q_exp = list_to_query(rest_of_query_list)
    or_query = query_list[0] & q_exp
    return or_query


def get_date_range_from_date_input(get_value):
    try:
        created_before_date = created_after_date = DT.datetime.strptime(get_value, DATE_FORMAT).date()
    except ValueError:
        # if the date isn't formatted as per the query form, use ineffective values
        created_before_date = EARLIEST_GLOSS_CREATION_DATE
        created_after_date = DT.datetime.now().date()
    return created_before_date, created_after_date


def convert_getlist_values_to_machine_values_list(model, search_form, field, values_list, coerce=True):
    if field not in model.get_field_names():
        if field not in search_form.fields.keys():
            return []
        return values_list
    model_field = model.get_field(field)
    if not hasattr(model_field, 'field_choice_category'):
        return values_list

    numerical_values = [v for v in values_list if re.match(r"^[1-9]\d*$", v)]
    coerced_values = list(map(int, numerical_values))

    machine_values_for_field = [fc.machine_value for fc in FieldChoice.objects.filter(field=model_field.field_choice_category)]
    if coerce:
        confirmed_values = [v for v in coerced_values if v in machine_values_for_field]
    else:
        confirmed_values = [v for v in numerical_values if int(v) in machine_values_for_field]
    return confirmed_values


def coerce_values_to_numbers(vals):
    values = [int(v) for v in vals if re.match(r"[1-9]\d*$", v)]
    return values


def filter_values_on_domain(vals, domain):
    values = [v for v in vals if re.match(r"[1-9]\d*$", v) and v in domain]
    return values


def parse_gloss_ids_from_value(value):
    split_values = value.strip().split()
    return coerce_values_to_numbers(split_values)


def filter_gloss_ids_of_textarea(value):
    """
    Used by form SearchGlossIds, Gloss Search by Gloss Ids
    :view: GlossListView, AnnotatedGlossListView, SenseListView
    :param value: string containing gloss ids separated by white space or commas
    :return: string containing gloss ids separated by newline characters
    """
    split_values = value.strip().split()
    filtered_values = [v for v in split_values if re.match(r"[1-9]\d*$", v)]
    return '\n'.join(filtered_values)


def query_parameters_this_gloss(phonology_focus, phonology_matrix):
    # this is used to determine a default query for the case the user showed all glosses and there are no parameters
    # when the user is looking at a specific gloss and no query parameters are active, this determines what to show
    # the function gets parameters for non-empty fields of the gloss
    # it then determines for each field what the relevant field of the Gloss Search Form is

    fields_with_choices = fields_to_fieldcategory_dict()

    query_parameters = dict()
    for field_key in phonology_focus:
        field_value = phonology_matrix[field_key]
        if field_key in fields_with_choices.keys():
            # this assumes the field_key is unique
            # the value the key is mapped to ends up being a list inside a list, as needed by the Gloss Search Form
            # for multiselect values
            field_key = field_key + '[]'
            query_parameters[field_key] = []
            query_parameters[field_key].append(field_value)
        elif field_key in ['weakdrop', 'weakprop', 'domhndsh_letter', 'domhndsh_number',
                           'subhndsh_letter', 'subhndsh_number', 'repeat', 'altern', 'hasRelationToForeignSign',
                           'inWeb', 'isNew', 'isablend', 'ispartofablend']:
            # these mappings match the choices in the Gloss Search Form
            NEUTRALBOOLEANCHOICES = {'None': '1', 'True': '2', 'False': '3'}
            query_parameters[field_key] = NEUTRALBOOLEANCHOICES.get(field_value, '1')
        elif field_key in ['defspublished', 'hasmultiplesenses', 'hasannotatedsentences']:
            # these mappings match the choices in the Gloss Search Form and get_queryset
            # some of these are legacy mappings
            YESNOCHOICES = {'None': '-', 'True': _('Yes'), 'False': _('No')}
            query_parameters[field_key] = YESNOCHOICES.get(field_value, '-')
        else:
            query_parameters[field_key] = field_value
    return query_parameters


def apply_language_filters_to_results(model, qs, query_parameters):
    # Evaluate all gloss/language search fields
    # this needs to be done explicitly so the respective filters are applied in sequence
    # [identified during testing:] if the filters are mapped to Q expressions they end up filtering too many results away
    # in the case that more than one field has been filled in
    # Here the expressions and order matches that of get_queryset
    # the function convert_query_parameters_to_filter (below) creates the Q expression for filtering
    gloss_prefix = 'gloss__' if model in [GlossSense, AnnotatedGloss] else ''

    gloss_search_field_prefix = "glosssearch_"
    len_gloss_search_field_prefix = len(gloss_search_field_prefix)
    keyword_search_field_prefix = "keyword_"
    len_keyword_search_field_prefix = len(keyword_search_field_prefix)
    lemma_search_field_prefix = "lemma_"
    len_lemma_search_field_prefix = len(lemma_search_field_prefix)
    text_filter = 'iregex' if USE_REGULAR_EXPRESSIONS else 'icontains'

    for get_key, get_value in query_parameters.items():
        if get_key.startswith(gloss_search_field_prefix) and get_value != '':
            language_code_2char = get_key[len_gloss_search_field_prefix:]
            language = Language.objects.filter(language_code_2char=language_code_2char).first()
            query_filter_annotation_text = gloss_prefix + 'annotationidglosstranslation__text__' + text_filter
            query_filter_annotation_language = gloss_prefix + 'annotationidglosstranslation__language'
            qs = qs.filter(**{query_filter_annotation_text: get_value,
                              query_filter_annotation_language: language})
        elif get_key.startswith(lemma_search_field_prefix) and get_value != '':
            language_code_2char = get_key[len_lemma_search_field_prefix:]
            language = Language.objects.filter(language_code_2char=language_code_2char).first()
            query_filter_lemma_text = gloss_prefix + 'lemma__lemmaidglosstranslation__text__' + text_filter
            query_filter_lemma_language = gloss_prefix + 'lemma__lemmaidglosstranslation__language'
            qs = qs.filter(**{query_filter_lemma_text: get_value,
                              query_filter_lemma_language: language})
        elif get_key.startswith(keyword_search_field_prefix) and get_value != '':
            language_code_2char = get_key[len_keyword_search_field_prefix:]
            language = Language.objects.filter(language_code_2char=language_code_2char).first()
            query_filter_sense_text = gloss_prefix + 'translation__translation__text__' + text_filter
            query_filter_sense_language = gloss_prefix + 'translation__language'
            qs = qs.filter(**{query_filter_sense_text: get_value,
                              query_filter_sense_language: language})
    return qs


def matching_file_exists(videofile):
    video_file_full_path = Path(WRITABLE_FOLDER, videofile)
    if video_file_full_path.exists():
        return True
    else:
        return False


def apply_video_filters_to_results(model, qs, query_parameters):
    # The 'hasvideo' form field has these choices: [('0', '-'), ('2', _('Yes')), ('3', _('No'))]
    gloss_prefix = 'gloss__' if model in [GlossSense, AnnotatedGloss] else ''
    filter_id = gloss_prefix + 'id__in'
    gloss_ids = [gl.id if model == Gloss else gl.gloss.id for gl in qs]
    if 'hasvideo' not in query_parameters.keys() or query_parameters['hasvideo'] not in ['2', '3']:
        return qs
    glossvideo_queryset = GlossVideo.objects.filter(gloss__id__in=gloss_ids, glossvideonme=None, glossvideoperspective=None, version=0)
    queryset_res = glossvideo_queryset.values('id', 'videofile')
    if query_parameters['hasvideo'] == '2':
        # '2' is the True choice
        results = [qv['id'] for qv in queryset_res
                   if matching_file_exists(qv['videofile'])]
        gloss_video_objects = GlossVideo.objects.filter(id__in=results)
        gloss_ids = [gv.gloss.id for gv in gloss_video_objects]
    else:
        # '3' is the False choice
        results = [qv['id'] for qv in queryset_res
                   if not matching_file_exists(qv['videofile'])]
        gloss_video_objects = GlossVideo.objects.filter(id__in=results)
        gloss_ids = [gv.gloss.id for gv in gloss_video_objects]
        # add glosses to results if the gloss has no gloss video at all
        null_videos = qs.filter(Q(**{gloss_prefix + 'glossvideo__isnull': True}))
        gloss_ids_without_video = [gl.id if model == Gloss else gl.gloss.id for gl in null_videos]
        gloss_ids = list(set(gloss_ids).union(gloss_ids_without_video))
    return qs.filter(Q(**{filter_id: gloss_ids}))


def apply_nmevideo_filters_to_results(model, qs, query_parameters):
    # The 'hasnmevideo' form field has these choices: [('0', '-'), ('2', _('Yes')), ('3', _('No'))]
    gloss_prefix = 'gloss__' if model in [GlossSense, AnnotatedGloss] else ''
    filter_id = gloss_prefix + 'id__in'
    gloss_ids = [gl.id if model == Gloss else gl.gloss.id for gl in qs]
    if 'hasnmevideo' not in query_parameters.keys() or query_parameters['hasnmevideo'] not in ['2', '3']:
        return qs
    glossvideo_queryset = GlossVideoNME.objects.filter(gloss__id__in=gloss_ids, version=0)
    queryset_res = glossvideo_queryset.values('id', 'videofile')
    if query_parameters['hasnmevideo'] == '2':
        # '2' is the True choice
        results = [qv['id'] for qv in queryset_res
                   if matching_file_exists(qv['videofile'])]
    else:
        # '3' is the False choice
        results = [qv['id'] for qv in queryset_res
                   if not matching_file_exists(qv['videofile'])]
    gloss_video_objects = GlossVideoNME.objects.filter(id__in=results)
    gloss_ids = [gv.gloss.id for gv in gloss_video_objects]
    return qs.filter(Q(**{filter_id: gloss_ids}))


def convert_query_parameters_to_filter(query_parameters):
    """
    Maps the query parameters to a giant Q expression
    :view: GlossListView, AnnotatedGlossListView, SenseListView
    :model: Gloss
    """
    glosssearch = "glosssearch_"
    lemmasearch = "lemma_"
    keywordsearch = "keyword_"
    text_filter = 'iregex' if USE_REGULAR_EXPRESSIONS else 'icontains'
    gloss_fields = {}
    for fname in Gloss.get_field_names():
        gloss_fields[fname] = Gloss.get_field(fname)

    # the following initialises fields_with_choices to default Gloss fields: FIELDS['main'] + FIELDS['phonology'] + FIELDS['semantics']
    fields_with_choices = fields_to_fieldcategory_dict()
    multiple_select_gloss_fields = [fieldname + '[]' for fieldname in Gloss.get_field_names()
                                    if fieldname in fields_with_choices.keys()]

    query_list = []
    for get_key, get_value in query_parameters.items():
        if get_key in ['search_type', 'isRepresentative', 'annotatedSentenceContains']:
            continue
        elif get_key == 'glossids':
            glossids = parse_gloss_ids_from_value(get_value)
            query_list.append(Q(id__in=glossids))
        elif get_key.startswith(glosssearch) or get_key.startswith(lemmasearch) \
                or get_key.startswith(keywordsearch):
            # because of joining tables, these are done in a separate function
            # and directly applied to the query results (see previous function)
            continue
        elif get_key == 'search' and get_value:
            query_filter_annotation_text = 'annotationidglosstranslation__text__' + text_filter
            query = Q(**{query_filter_annotation_text: get_value})
            if re.match(r'^\d+$', get_value):
                query = query | Q(sn__exact=get_value)
            query_list.append(query)

        elif get_key == 'translation' and get_value:
            query_filter_sense_text = 'translation__translation__text__' + text_filter
            query_list.append(Q(**{query_filter_sense_text: get_value}))

        elif get_key == 'hasphonologicalvariations' and get_value != '':
            gloss_ids_with_phonological_variations = PhonologicalVariation.objects.values_list('gloss_id',
                                                                                               flat=True).distinct()
            if get_value == PhonologicalVariationFilter.HAS_VARIATION.value:
                query_list.append(Q(pk__in=gloss_ids_with_phonological_variations))
            elif get_value == PhonologicalVariationFilter.NO_VARIATION.value:
                query_list.append(~Q(pk__in=gloss_ids_with_phonological_variations))
            else:
                continue

        elif get_key == 'inWeb' and get_value != '':
            val = get_value == '2'
            query_list.append(Q(inWeb__exact=val))

        elif get_key == 'excludeFromEcv' and get_value != '':
            val = get_value == '2'
            query_list.append(Q(excludeFromEcv__exact=val))

        elif get_key in ['hasvideo', 'hasnmevideo'] and get_value != '':
            # this is done in a separate function
            continue

        elif get_key in ['hasothermedia'] and get_value != '':

            # Remember the pk of all glosses that have other media
            pks_for_glosses_with_othermedia = [ om.parent_gloss.pk for om in OtherMedia.objects.all() ]
            if get_value == '2':
                # value '1' filters glosses with othermedia
                query_list.append(Q(pk__in=pks_for_glosses_with_othermedia))
            elif get_value == '3':
                # the code for '3' excludes the above glosses from the results
                query_list.append(~Q(pk__in=pks_for_glosses_with_othermedia))

        elif get_key == 'hasRelationToForeignSign':
            pks_for_glosses_with_relations = [relation.gloss.pk
                                              for relation in RelationToForeignSign.objects.filter(gloss__archived__exact=False)]

            if get_value == '2':
                # value '1' filters glosses with a relation to a foreign sign
                query_list.append(Q(pk__in=pks_for_glosses_with_relations))
            elif get_value == '3':
                # the code for "No" excludes the above glosses from the results
                query_list.append(~Q(pk__in=pks_for_glosses_with_relations))

        elif get_key == 'isablend':
            pks_for_gloss_blends = [blemorph.parent_gloss.pk
                                    for blemorph in BlendMorphology.objects.filter(parent_gloss__archived__exact=False,
                                                                                   glosses__archived__exact=False)]

            if get_value == '2':  # glosses that are blends
                query_list.append(Q(pk__in=pks_for_gloss_blends))
            elif get_value == '3':
                # the code for "No" excludes the above glosses from the results
                query_list.append(~Q(pk__in=pks_for_gloss_blends))

        elif get_key == 'ispartofablend':
            pks_for_glosses_of_blends = [blemorph.glosses.pk
                                         for blemorph in BlendMorphology.objects.filter(parent_gloss__archived__exact=False,
                                                                                        glosses__archived__exact=False)]

            if get_value == '2':  # glosses that are part of blends
                query_list.append(Q(pk__in=pks_for_glosses_of_blends))
            elif get_value == '3':
                # the code for "No" excludes the above glosses from the results
                query_list.append(~Q(pk__in=pks_for_glosses_of_blends))

        elif get_key == 'relationToForeignSign':
            relations = RelationToForeignSign.objects.filter(gloss__archived__exact=False,
                                                             other_lang_gloss__icontains=get_value)
            potential_pks = [relation.gloss.pk for relation in relations]
            query_list.append(Q(pk__in=potential_pks))

        elif get_key == 'defspublished' and get_value:
            val = get_value == 'yes'
            query_list.append(Q(definition__published=val))

        elif get_key == 'hasmultiplesenses' and get_value:
            val = get_value == 'yes'
            if val:
                multiple_senses = [gsv['gloss'] for gsv in GlossSense.objects.values(
                    'gloss').annotate(Count('id')).filter(id__count__gt=1)]
            else:
                multiple_senses = [gsv['gloss'] for gsv in GlossSense.objects.values(
                    'gloss').annotate(Count('id')).filter(id__count=1)]
            query_list.append(Q(id__in=multiple_senses))

        elif get_key == 'hasannotatedsentences' and get_value:
            glosses_with_annotated_sentences = [gsv['gloss'] for gsv in AnnotatedGloss.objects.values('gloss')]
            val = get_value == 'yes'
            if val:
                query_list.append(Q(pk__in=glosses_with_annotated_sentences))
            else:
                query_list.append(~Q(pk__in=glosses_with_annotated_sentences))

        elif get_key == 'negative' and get_value:
            sentences_with_negative_type = ExampleSentence.objects.filter(negative__exact=True)
            sentences_with_other_type = ExampleSentence.objects.filter(negative__exact=False)
            if get_value == 'yes':  # only senses with negative sentences
                glosssenses = GlossSense.objects.filter(
                    sense__exampleSentences__in=sentences_with_negative_type).distinct()
            else:  # only senses sentences that are not negative
                glosssenses = GlossSense.objects.filter(
                    sense__exampleSentences__in=sentences_with_other_type).distinct()
            relevant_glosses = [gs.gloss.pk for gs in glosssenses]
            query_list.append(Q(pk__in=relevant_glosses))

        elif get_key == 'sentenceType[]' and get_value:
            sentences_with_this_type = ExampleSentence.objects.filter(sentenceType__machine_value__in=get_value)
            glosssenses = GlossSense.objects.filter(sense__exampleSentences__in=sentences_with_this_type).distinct()
            relevant_glosses = [gs.gloss.pk for gs in glosssenses]
            query_list.append(Q(pk__in=relevant_glosses))

        elif get_key in ['definitionContains']:
            definitions_with_this_text = Definition.objects.filter(text__icontains=get_value)

            # Remember the pk of all glosses that are referenced in the collection definitions
            pks_for_glosses_with_these_definitions = [definition.gloss.pk for definition in definitions_with_this_text]
            query_list.append(Q(pk__in=pks_for_glosses_with_these_definitions))

        elif get_key == 'dialect[]':
            query_list.append(Q(dialect__in=get_value))

        elif get_key == 'tags[]':
            values = coerce_values_to_numbers(get_value)
            pks_for_glosses_with_tags = list(
                TaggedItem.objects.filter(tag__id__in=values).values_list('object_id', flat=True))
            query_list.append(Q(pk__in=pks_for_glosses_with_tags))

        elif get_key == 'signlanguage[]':
            query_list.append(Q(lemma__dataset__signlanguage__in=get_value))
        elif get_key == 'definitionRole[]':
            # Find all definitions with this role
            definitions_with_this_role = Definition.objects.filter(role__machine_value__in=get_value)
            # Remember the pk of all glosses that are referenced in the collection definitions
            pks_for_glosses_with_these_definitions = [definition.gloss.pk for definition in definitions_with_this_role]
            query_list.append(Q(pk__in=pks_for_glosses_with_these_definitions))
        elif get_key == 'hasComponentOfType[]':
            morphdefs_with_correct_role = MorphologyDefinition.objects.filter(role__machine_value__in=get_value)
            pks_for_glosses_with_morphdefs_with_correct_role = [morphdef.parent_gloss.pk for morphdef in morphdefs_with_correct_role]
            query_list.append(Q(pk__in=pks_for_glosses_with_morphdefs_with_correct_role))
        elif get_key[:-2] == 'semField':
            q_filter = 'semField__in'
            query_list.append(Q(**{q_filter: get_value}))
        elif get_key[:-2] == 'derivHist':
            q_filter = 'derivHist__in'
            query_list.append(Q(**{q_filter: get_value}))
        elif get_key == 'useInstr':
            query_list.append(Q(useInstr__icontains=get_value))
        elif get_key in ['createdBefore', 'createdAfter']:
            created_before_date, created_after_date = get_date_range_from_date_input(get_value)
            if get_key == 'createdBefore':
                query_list.append(Q(creationDate__range=(EARLIEST_GLOSS_CREATION_DATE, created_before_date)))
            elif get_key == 'createdAfter':
                query_list.append(Q(creationDate__range=(created_after_date, DT.datetime.now())))
        elif get_key == 'createdBy':
            query_list.append(Q(**{'creator__first_name__icontains': get_value}) |
                              Q(**{'creator__last_name__icontains': get_value}))
        elif get_key in multiple_select_gloss_fields:
            mapped_key = get_key[:-2]
            q_filter = mapped_key + '__machine_value__in'
            query_list.append(Q(** {q_filter: get_value}))
        elif get_key in ['hasRelation[]']:
            relations_with_this_role = Relation.objects.filter(role_fk__machine_value__in=get_value)
            pks_for_glosses_with_correct_relation = [relation.source.pk for relation in relations_with_this_role]
            query_list.append(Q(pk__in=pks_for_glosses_with_correct_relation))
        elif get_key in ['relation']:
            potential_targets = Gloss.objects.filter(annotationidglosstranslation__text__icontains=get_value)
            relations = Relation.objects.filter(target__in=potential_targets)
            potential_pks = [relation.source.pk for relation in relations]
            query_list.append(Q(pk__in=potential_pks))
        elif get_key in ['morpheme']:
            # Filter all glosses that contain this morpheme in their simultaneous morphology
            try:
                selected_morpheme = Morpheme.objects.get(pk=int(get_value))
                potential_pks = [appears.parent_gloss.pk for appears in SimultaneousMorphologyDefinition.objects.filter(morpheme=selected_morpheme)]
                query_list.append(Q(pk__in=potential_pks))
            except (ObjectDoesNotExist, ValueError):
                # This error should not occur, the input search form requires the selection of a morpheme from a list
                # If the user attempts to input a string, it is ignored by the gloss list search form
                print("convert_query_parameters_to_filter: Morpheme not found: ", get_value)
                continue
        elif get_key in ['hasComponentOfType']:
            # Look for "compound-components" of the indicated type.
            # Compound Components are defined in class[MorphologyDefinition]
            morphdefs_with_correct_role = MorphologyDefinition.objects.filter(role__machine_value__in=get_value)
            pks_for_glosses_with_morphdefs_with_correct_role = [morphdef.parent_gloss.pk for morphdef in morphdefs_with_correct_role]
            query_list.append(Q(pk__in=pks_for_glosses_with_morphdefs_with_correct_role))
        elif get_key in ['mrpType[]']:
            # Get all Morphemes of the indicated mrpType
            target_morphemes = [ m.id for m in Morpheme.objects.filter(mrpType__machine_value__in=get_value) ]
            # this only works in the query is Sign or Morpheme
            query_list.append(Q(id__in=target_morphemes))

        elif get_key in gloss_fields.keys():
            # not sure if this is needed, this case is Gloss fields rather than GlossSearchForm fields
            # this should be the fall through for fields not in multiselect and not covered above
            # it could happen that a ForeignKey field falls through which is not included in multiselect
            field_obj = Gloss.get_field(get_key)

            if type(field_obj) in [CharField, TextField]:
                q_filter = get_key + '__icontains'
            elif hasattr(field_obj, 'field_choice_category'):
                # just in case, field choice field that is not multi-select
                q_filter = get_key + '__machine_value'
            else:
                q_filter = get_key + '__exact'

            if isinstance(field_obj, BooleanField):
                q_value = {'0': '', '1': None, '2': True, '3': False}.get(get_value, '')
                if q_value == '':
                    continue
            else:
                q_value = get_value
            kwargs = {q_filter: q_value}
            query_list.append(Q(**kwargs))
        else:
            print('convert_query_parameters_to_filter: not implemented for ', get_key)
            pass

    # make a filter from the list of Q elements
    # a singleton is treated differently from more than one
    if not query_list:
        # query_list is empty, this will return everything since nothing was filtered
        query = Q()
    elif len(query_list) == 1:
        query = query_list[0]
    else:
        # length of query_list is greater than 1
        query = list_to_query(query_list)
    return query


def convert_query_parameters_to_annotatedgloss_filter(query_parameters):
    """
    Maps the query parameters to a giant Q expression
    :view: AnnotatedGlossListView
    :model: AnnotatedGloss
    """
    query_list = []
    for get_key, get_value in query_parameters.items():
        if get_key in ['isRepresentative'] and get_value:
            if get_value == 'yes':
                annotatedglosses = AnnotatedGloss.objects.filter(isRepresentative__exact=True).distinct()
            else:
                annotatedglosses = AnnotatedGloss.objects.filter(isRepresentative__exact=False).distinct()

            relevant_glosses = [ag.id for ag in annotatedglosses]
            query_list.append(Q(id__in=relevant_glosses))

        elif get_key in ['annotatedSentenceContains'] and get_value:
            sentence_translations_with_this_text = AnnotatedSentenceTranslation.objects.filter(
                text__icontains=get_value)
            sentences_with_this_text = [est.annotatedsentence.id for est in sentence_translations_with_this_text]
            query_list.append(Q(annotatedsentence__id__in=sentences_with_this_text))
        else:
            continue

    # make a filter from the list of Q elements
    # a singleton is treated differently from more than one
    if not query_list:
        # query_list is empty, this will return everything since nothing was filtered
        query = Q()
    elif len(query_list) == 1:
        query = query_list[0]
    else:
        # length of query_list is greater than 1
        query = list_to_query(query_list)
    return query


def pretty_print_query_fields(dataset_languages, query_parameters):
    # this function determines what to show when a Query Parameters table is shown
    # some of the fields do not match those in the Gloss Search Form
    # the code checks whether the field exists in the Gloss model or in the Gloss Search Form
    # print statements are shown in the log in cases where no appropriate description was found
    # it is expected that as the functionality of Query Parameters is extended that the descriptions will evolve
    # depending on what the user wants to be able to do
    gloss_fields = Gloss.get_field_names()
    form_fields = GlossSearchForm.get_field_names()
    gloss_search_field_prefix = "glosssearch_"
    keyword_search_field_prefix = "keyword_"
    lemma_search_field_prefix = "lemma_"
    query_dict = dict()
    for key in query_parameters:
        if key.startswith(gloss_search_field_prefix) or key.startswith(keyword_search_field_prefix) \
                or key.startswith(lemma_search_field_prefix) or key == 'translation':
            # language-based fields are done later
            continue
        elif key == 'search_type':
            query_dict[key] = gettext("Search Type")
        elif key == 'glossids':
            query_dict[key] = gettext("Gloss Ids")
        elif key == 'dialect[]':
            query_dict[key] = gettext("Dialect")
        elif key == 'signlanguage[]':
            query_dict[key] = gettext("Sign Language")
        elif key == 'definitionRole[]':
            query_dict[key] = gettext("Note Type")
        elif key[-2:] == '[]':
            if key[:-2] in gloss_fields:
                query_dict[key] = Gloss.get_field(key[:-2]).verbose_name.encode('utf-8').decode()
            elif key[:-2] in form_fields:
                query_dict[key] = GlossSearchForm.get_field(key[:-2]).label.encode('utf-8').decode()
            elif key[:-2] in ['sentenceType']:
                query_dict[key] = SentenceForm.get_field('sentenceType').label.encode('utf-8').decode()
            else:
                print('pretty_print_query_fields: multiple select field not found in Gloss or GlossSearchForm: ', key)
                query_dict[key] = key
        elif key not in gloss_fields:
            if key == 'negative':
                query_dict[key] = gettext("Negative")
            elif key == 'isRepresentative':
                query_dict[key] = gettext("Is Representative")
            elif key == 'sentenceContains':
                query_dict[key] = gettext("Sentence Contains")
            elif key == 'annotatedSentenceContains':
                query_dict[key] = gettext("Annotated Sentence Contains")
            elif key in form_fields:
                query_dict[key] = GlossSearchForm.get_field(key).label.encode('utf-8').decode()
            else:
                print('pretty_print_query_fields: key not in gloss_fields, not in form_fields:', key)
                query_dict[key] = key
        else:
            query_dict[key] = Gloss.get_field(key).verbose_name.encode('utf-8').decode()

    for language in dataset_languages:
        glosssearch_field_name = gloss_search_field_prefix + language.language_code_2char
        if glosssearch_field_name in query_parameters:
            query_dict[glosssearch_field_name] = _('Annotation ID Gloss') + " (" + language.name + ")"
        lemma_field_name = lemma_search_field_prefix + language.language_code_2char
        if lemma_field_name in query_parameters:
            query_dict[lemma_field_name] = _('Lemma ID Gloss') + " (" + language.name + ")"
        keyword_field_name = keyword_search_field_prefix + language.language_code_2char
        if keyword_field_name in query_parameters:
            query_dict[keyword_field_name] = _('Senses') + " (" + language.name + ")"
        if 'translation' in query_parameters:
            query_dict['translation'] = _('Search Senses')
    return query_dict


def pretty_print_query_values(dataset_languages, query_parameters):
    # this function maps the Gloss Search Form field values back to a human readable value
    # for display in Query Parameters

    # set up some mappings
    # if Query Parameters is made into a model, these will eventually become coded elsewhere
    # right now, they're localised here
    gloss_search_field_prefix = "glosssearch_"
    keyword_search_field_prefix = "keyword_"
    lemma_search_field_prefix = "lemma_"
    NEUTRALBOOLEANCHOICES = {'0': _('Neutral'), '1': _('Neutral'), '2': _('Yes'), '3': _('No')}
    UNKNOWNBOOLEANCHOICES = {'0': _('-'), '2': _('True'), '3': _('False')}
    NULLBOOLEANCHOICES = {'0': _('-'), '2': _('True'), '3': _('False')}
    YESNOCHOICES = {'0': '-', 'yes': _('Yes'), 'no': _('No'), '2': _('Yes'), '3': _('No')}
    SEARCH_TYPE_CHOICES = {
        'sign': _("Search Sign"),
        'sense': _("Search Senses"),
        'sign_or_morpheme': _("Search Sign or Morpheme"),
        'morpheme': _("Search Morpheme"),
        'sign_handshape': _("Search Sign by Handshape"),
        'handshape': _("Search Handshape"),
        'lemma': _("Search Lemma"),
        'annotatedsentence': _("Annotated Gloss Sentence")
    }
    query_dict = dict()
    for key in query_parameters:
        if key == 'search_type':
            query_dict[key] = SEARCH_TYPE_CHOICES.get(query_parameters[key], 'sign')
        elif key == 'dialect[]':
            choices_for_category = Dialect.objects.filter(id__in=query_parameters[key])
            query_dict[key] = [ choice.signlanguage.name + "/" + choice.name for choice in choices_for_category ]
        elif key == 'signlanguage[]':
            choices_for_category = SignLanguage.objects.filter(id__in=query_parameters[key])
            query_dict[key] = [ choice.name for choice in choices_for_category ]
        elif key == 'definitionRole[]':
            # this is a Note
            choices_for_category = FieldChoice.objects.filter(field__iexact='NoteType', machine_value__in=query_parameters[key])
            query_dict[key] = [choice.name for choice in choices_for_category]
        elif key == 'hasComponentOfType[]':
            choices_for_category = FieldChoice.objects.filter(field__iexact='MorphologyType', machine_value__in=query_parameters[key])
            query_dict[key] = [choice.name for choice in choices_for_category]
        elif key == 'tags[]':
            tag_objects = Tag.objects.filter(id__in=query_parameters[key])
            tag_names = [t.name for t in tag_objects]
            query_dict[key] = tag_names
        elif key[-2:] == '[]':
            if key in ['hasRelation[]']:
                choices_for_category = FieldChoice.objects.filter(field='RelationRole', machine_value__in=query_parameters[key])
            # in the Gloss Search Form, multiple choice fields have a list of values
            # these are all displayed in the Query Parameters display (as non-selectable buttons in the template)
            elif key[:-2] in ['domhndsh', 'subhndsh', 'final_domhndsh', 'final_subhndsh']:
                choices_for_category = Handshape.objects.filter(machine_value__in=query_parameters[key])
            elif key[:-2] in ['semField']:
                choices_for_category = SemanticField.objects.filter(machine_value__in=query_parameters[key])
            elif key[:-2] in ['derivHist']:
                choices_for_category = DerivationHistory.objects.filter(machine_value__in=query_parameters[key])
            else:
                field = key[:-2]
                if field in ['sentenceType']:
                    field_category = 'SentenceType'
                elif field in ['mrpType']:
                    # this is a field of Morpheme
                    field_category = 'MorphemeType'
                else:
                    field_category = Gloss.get_field(field).field_choice_category
                choices_for_category = FieldChoice.objects.filter(field__iexact=field_category, machine_value__in=query_parameters[key])
            query_dict[key] = [choice.name for choice in choices_for_category]
        elif key.startswith(gloss_search_field_prefix) or key.startswith(keyword_search_field_prefix) or key.startswith(lemma_search_field_prefix):
            continue
        elif key in ['weakdrop', 'weakprop']:
            query_dict[key] = NEUTRALBOOLEANCHOICES.get(query_parameters[key], NEUTRALBOOLEANCHOICES['0'])
        elif key in ['domhndsh_letter', 'domhndsh_number', 'subhndsh_letter', 'subhndsh_number']:
            query_dict[key] = UNKNOWNBOOLEANCHOICES.get(query_parameters[key], UNKNOWNBOOLEANCHOICES['0'])
        elif key in ['repeat', 'altern']:
            query_dict[key] = UNKNOWNBOOLEANCHOICES.get(query_parameters[key], UNKNOWNBOOLEANCHOICES['0'])
        elif key in ['hasRelationToForeignSign', 'isablend', 'ispartofablend']:
            if query_parameters[key] in ['2']:
                query_dict[key] = _('Yes')
            elif query_parameters[key] in ['3']:
                query_dict[key] = _('No')
        elif key in ['hasphonologicalvariations', 'inWeb', 'isNew', 'excludeFromEcv', 'hasvideo', 'hasnmevideo', 'hasothermedia']:
            query_dict[key] = NULLBOOLEANCHOICES.get(query_parameters[key], NULLBOOLEANCHOICES['0'])
        elif key in ['defspublished', 'hasmultiplesenses', 'negative', 'hasannotatedsentences']:
            query_dict[key] = YESNOCHOICES.get(query_parameters[key], YESNOCHOICES['0'])
        elif key in ['hasComponentOfType']:
            choices_for_category = FieldChoice.objects.filter(field__iexact='MorphologyType', machine_value__in=query_parameters[key])
            query_dict[key] = [choice.name for choice in choices_for_category][0]
        elif key in ['mrpType']:
            choices_for_category = FieldChoice.objects.filter(field__iexact='MorphemeType', machine_value__in=query_parameters[key])
            query_dict[key] = [choice.name for choice in choices_for_category][0]
        elif key in ['morpheme']:
            try:
                morpheme_object = Gloss.objects.get(pk=int(query_parameters[key]))
                query_dict[key] = morpheme_object.idgloss
            except (ObjectDoesNotExist, MultipleObjectsReturned, ValueError):
                query_dict[key] = query_parameters[key]
        elif key in ['createdBefore', 'createdAfter']:
            try:
                created_date = DT.datetime.strptime(query_parameters[key], DATE_FORMAT).date()
                query_dict[key] = created_date.strftime(DATE_FORMAT)
            except ValueError:
                query_dict[key] = query_parameters[key]
        else:
            # key can be keyword, just print the value
            # includes relationToForeignSign, relation
            query_dict[key] = query_parameters[key]

    for language in dataset_languages:
        glosssearch_field_name = gloss_search_field_prefix + language.language_code_2char
        if glosssearch_field_name in query_parameters:
            query_dict[glosssearch_field_name] = query_parameters[glosssearch_field_name]
        lemma_field_name = lemma_search_field_prefix + language.language_code_2char
        if lemma_field_name in query_parameters:
            query_dict[lemma_field_name] = query_parameters[lemma_field_name]
        keyword_field_name = keyword_search_field_prefix + language.language_code_2char
        if keyword_field_name in query_parameters:
            query_dict[keyword_field_name] = query_parameters[keyword_field_name]

    return query_dict


def query_parameters_toggle_fields(query_parameters):
    query_fields_focus = []
    query_fields_parameters = []
    for qp_key in query_parameters.keys():
        if qp_key in ['search_type', 'isRepresentative', 'annotatedSentenceContains', 'glossids']:
            continue
        if qp_key.startswith(GlossSearchForm.gloss_search_field_prefix) or \
                qp_key.startswith(GlossSearchForm.lemma_search_field_prefix) or \
                qp_key.startswith(GlossSearchForm.keyword_search_field_prefix):
            continue
        if qp_key[:-2] in GLOSS_LIST_DISPLAY_FIELDS:
            continue
        if qp_key == 'hasRelation[]':
            query_fields_parameters.append(('hasRelation', query_parameters[qp_key]))
        if qp_key == 'signlanguage[]':
            query_fields_parameters.append(('signlanguage', query_parameters[qp_key]))
        if qp_key[-2:] == '[]':
            query_fields_focus.append(qp_key[:-2])
        else:
            query_fields_focus.append(qp_key)

    if 'hasRelationToForeignSign' in query_fields_focus and 'relationToForeignSign' not in query_fields_focus:
        if query_parameters['hasRelationToForeignSign'] == '2':
            # If hasRelationToForeignSign is True, show the relations in the result table
            query_fields_focus.append('relationToForeignSign')

    gloss_list_display_fields = GLOSS_LIST_DISPLAY_FIELDS
    toggle_gloss_list_display_fields = [(gloss_list_field,
                                         GlossSearchForm.get_field(gloss_list_field).label.encode(
                                             'utf-8').decode()) for gloss_list_field in gloss_list_display_fields]

    toggle_query_parameter_fields = []
    for query_field in query_fields_focus:
        if query_field == 'search_type':
            # don't show a button for this
            continue
        if query_field == 'dialect':
            toggle_query_parameter = (query_field, _("Dialect"))
        elif query_field == 'signlanguage':
            toggle_query_parameter = (query_field, _("Sign Language"))
        elif query_field in GlossSearchForm.get_field_names():
            toggle_query_parameter = (query_field,
                                      GlossSearchForm.get_field(query_field).label.encode('utf-8').decode())
        elif query_field == 'sentenceType':
            toggle_query_parameter = (query_field, _("Sentence Type"))
        elif query_field == 'negative':
            toggle_query_parameter = (query_field, _("Negative"))
        elif query_field == 'isRepresentative':
            toggle_query_parameter = (query_field, _("Is Representative"))
        elif query_field == 'sentenceContains':
            toggle_query_parameter = (query_field, _("Sentence Contains"))
        elif query_field == 'annotatedSentenceContains':
            toggle_query_parameter = (query_field, _("Annotated Sentence Contains"))
        else:
            toggle_query_parameter = (query_field, query_field.capitalize())
        toggle_query_parameter_fields.append(toggle_query_parameter)

    toggle_publication_fields = []
    if 'publication' in SEARCH_BY.keys():
        for publication_field in SEARCH_BY['publication']:
            toggle_publication_fields.append((publication_field,
                                              GlossSearchForm.get_field(publication_field).label.encode(
                                                  'utf-8').decode()))

    return query_fields_focus, query_fields_parameters, \
        toggle_gloss_list_display_fields, toggle_query_parameter_fields, toggle_publication_fields


def search_fields_from_get(searchform, GET):
    """
    Collect non-empty search fields from GET into dictionary
    Called from get_context_data
    :form: MorphemeSearchForm, FocusGlossSearchForm, LemmaSearchForm
    :view: MorphemeListView, MinimalPairsListView, LemmaListView
    :model: Morpheme, Gloss, LemmaIdgloss
    """
    search_keys = []
    search_fields_to_populate = dict()
    if not searchform:
        return search_keys, search_fields_to_populate
    search_form_fields = searchform.fields.keys()
    model = type(searchform.instance)
    multiselect_fields_of_form = [field for field in get_multiselect_fieldnames() if field in search_form_fields]
    for get_key, get_value in GET.items():
        if get_key in ['filter']:
            continue
        if get_value in ['', '0']:
            continue
        if get_key.endswith('[]'):
            vals = GET.getlist(get_key)
            field = get_key[:-2]
            if field not in search_form_fields or not vals:
                continue
            values = convert_getlist_values_to_machine_values_list(model, searchform, field, vals, coerce=False)
            if not values:
                continue
            search_fields_to_populate[get_key] = values
            search_keys.append(get_key)
        elif get_key in ['translation', 'search', 'glossids']:
            search_fields_to_populate[get_key] = get_value
            # these fields are not stored in the search_keys list
        elif get_key not in search_form_fields:
            # skip csrf_token and page
            continue
        elif get_key in multiselect_fields_of_form:
            # url parameter is a multiselect but appears in the url without the brackets
            continue
        elif searchform.fields[get_key].widget.input_type == 'select':
            search_form_choices = list(dict(searchform.fields[get_key].widget.choices).keys())
            if get_key in HANDEDNESS_ARTICULATION_FIELDS + HANDSHAPE_ETYMOLOGY_FIELDS:
                if not re.match(r"^[1-9]\d*$", get_value) or int(get_value) not in search_form_choices:
                    continue
                search_fields_to_populate[get_key] = get_value
            elif get_value in search_form_choices:
                search_fields_to_populate[get_key] = get_value
                search_keys.append(get_key)
        else:
            # includes sortOrder
            search_fields_to_populate[get_key] = get_value
            search_keys.append(get_key)

    return search_keys, search_fields_to_populate


def queryset_from_get(formclass, searchform, GET, qs):
    """
    Function used by MorphemeListView
    Called from get_queryset
    :form: MorphemeSearchForm
    :view: MorphemeListView
    :model: Morpheme
    """
    text_filter = 'iregex' if USE_REGULAR_EXPRESSIONS else 'icontains'
    for get_key, get_value in GET.items():
        if get_key.endswith('[]'):
            if not get_value:
                continue
            # multiple select
            vals = GET.getlist(get_key)
            field = get_key[:-2]
            if field not in searchform.fields.keys() or not vals:
                continue
            values = convert_getlist_values_to_machine_values_list(Morpheme, searchform, field, vals)
            if field in ['dialect', 'semField', 'derivHist']:
                query_filter = field + '__in'
                qs = qs.filter(**{query_filter: values})
            elif field in ['signlanguage']:
                query_filter = 'lemma__dataset__signlanguage__in'
                qs = qs.filter(**{query_filter: values})
            elif field in ['definitionRole']:
                definitions_with_this_role = Definition.objects.filter(role__machine_value__in=values)
                pks_for_glosses_with_these_definitions = [definition.gloss.pk for definition in definitions_with_this_role]
                qs = qs.filter(pk__in=pks_for_glosses_with_these_definitions)
            elif field in ['tags']:
                morphemes_with_tag = list(
                    TaggedItem.objects.filter(tag__id__in=values).values_list('object_id', flat=True))
                qs = qs.filter(id__in=morphemes_with_tag)
            else:
                query_filter = field + '__machine_value__in'
                qs = qs.filter(**{query_filter: values})
        elif get_key not in searchform.fields.keys() \
                or get_value in ['', '0']:
            continue
        elif searchform.fields[get_key].widget.input_type in ['text']:
            if get_key in ['search', 'translation', 'sortOrder']:
                continue
            elif get_key in ['definitionContains']:
                definitions_with_this_text = Definition.objects.filter(text__icontains=get_value)
                pks_for_glosses_with_these_definitions = [definition.gloss.pk for definition in
                                                          definitions_with_this_text]
                qs = qs.filter(pk__in=pks_for_glosses_with_these_definitions)
            elif get_key in ['createdBy']:
                created_by_search_string = ' '.join(get_value.strip().split())  # remove redundant spaces
                qs = qs.annotate(
                    created_by=Concat('creator__first_name', V(' '), 'creator__last_name', output_field=CharField())) \
                    .filter(created_by__icontains=created_by_search_string)
            elif hasattr(searchform, 'gloss_search_field_prefix') and \
                    get_key.startswith(formclass.gloss_search_field_prefix):
                language_code_2char = get_key[len(formclass.gloss_search_field_prefix):]
                language = Language.objects.filter(language_code_2char=language_code_2char).first()
                query_filter_annotation_text = 'annotationidglosstranslation__text__' + text_filter
                qs = qs.filter(**{query_filter_annotation_text: get_value,
                                  'annotationidglosstranslation__language': language})
            elif hasattr(searchform, 'lemma_search_field_prefix') and \
                    get_key.startswith(formclass.lemma_search_field_prefix):
                language_code_2char = get_key[len(formclass.lemma_search_field_prefix):]
                language = Language.objects.filter(language_code_2char=language_code_2char).first()
                query_filter_lemma_text = 'lemma__lemmaidglosstranslation__text__' + text_filter
                qs = qs.filter(**{query_filter_lemma_text: get_value,
                                  'lemma__lemmaidglosstranslation__language': language})
            elif hasattr(searchform, 'keyword_search_field_prefix') and \
                    get_key.startswith(formclass.keyword_search_field_prefix):
                language_code_2char = get_key[len(formclass.keyword_search_field_prefix):]
                language = Language.objects.filter(language_code_2char=language_code_2char).first()
                query_filter_sense_text = 'translation__translation__text__' + text_filter
                qs = qs.filter(**{query_filter_sense_text: get_value,
                                  'translation__language': language})
            else:
                # normal text field
                query_filter = get_key + '__icontains'
                qs = qs.filter(**{query_filter: get_value})
                continue

        elif searchform.fields[get_key].widget.input_type in ['date']:
            created_before_date, created_after_date = get_date_range_from_date_input(get_value)
            if get_key == 'createdBefore':
                qs = qs.filter(creationDate__range=(EARLIEST_GLOSS_CREATION_DATE, created_before_date))
            elif get_key == 'createdAfter':
                qs = qs.filter(creationDate__range=(created_after_date, DT.datetime.now()))
        elif searchform.fields[get_key].widget.input_type in ['select']:
            if get_key in ['hasphonologicalvariations']:
                gloss_ids_with_phonological_variations = PhonologicalVariation.objects.values_list('gloss_id',
                                                                                                   flat=True).distinct()
                if get_value == PhonologicalVariationFilter.HAS_VARIATION.value:
                    qs = qs.filter(pk__in=gloss_ids_with_phonological_variations)
                elif get_value == PhonologicalVariationFilter.NO_VARIATION.value:
                    qs = qs.exclude(pk__in=gloss_ids_with_phonological_variations)
                continue
            elif get_key in ['inWeb', 'repeat', 'altern', 'isNew']:
                val = get_value == '2'
                key = get_key + '__exact'
            elif get_key in ['hasvideo', 'hasnmevideo']:
                # this is done in a separate function
                continue
            elif get_key in ['defspublished']:
                val = get_value == '2'
                key = 'definition__published'
            else:
                continue
            kwargs = {key: val}
            qs = qs.filter(**kwargs)

    return qs


def set_up_fieldchoice_translations(form, fields_with_choices):
    """
    Set up field choice choices in the form.
    This is done dynamically to make the choices language dependent (model translations).
    Called from __init__ method of the view
    :form: GlossSearchForm, MorphemeSearchForm, SentenceForm, FocusGlossSearchForm
    :view: GlossListView, MorphemeListView, SenseListView, MinimalPairsListView
    """
    for (fieldname, field_category) in fields_with_choices.items():
        if fieldname not in form.fields.keys():
            continue
        if fieldname == 'hasRelation':
            field_choices = FieldChoice.objects.filter(field='RelationRole', machine_value__gt=1).order_by('name')
        elif fieldname.startswith('semField'):
            field_choices = SemanticField.objects.all().order_by('name')
        elif fieldname.startswith('derivHist'):
            field_choices = DerivationHistory.objects.all().order_by('name')
        elif field_category == 'Handshape':
            field_choices = Handshape.objects.all().order_by('name')
        else:
            field_choices = FieldChoice.objects.filter(field__iexact=field_category).order_by('name')
        translated_choices = choicelist_queryset_to_translated_dict(field_choices, ordered=False,
                                                                    id_prefix='',
                                                                    shortlist=True)
        form.fields[fieldname].choices = translated_choices


def set_up_language_fields(model, view, form):
    """
    Set up the language fields of the form.
    This is done dynamically since they depend on the selected datasets.
    Called from get_context_data method of the view
    If only one translation language is used, the name of the language is omitted from the field label.
    :model: Gloss, Morpheme, GlossSense, LemmaIdgloss, AnnotatedSentence
    :form: GlossSearchForm, MorphemeSearchForm, FocusGlossSearchForm, LemmaSearchForm, AnnotatedSentenceForm
    :view: GlossListView, MorphemeListView, SenseListView, MinimalPairsListView, LemmaListView, AnnotatedSentenceListView
    """
    selected_datasets = get_selected_datasets(view.request)
    dataset_languages = get_dataset_languages(selected_datasets)
    interface_language = [view.request.LANGUAGE_CODE]
    count_languages = len(dataset_languages)
    for language in dataset_languages:
        if hasattr(form, 'gloss_search_field_prefix'):
            annotation_field_name = form.gloss_search_field_prefix + language.language_code_2char
            if model in [Morpheme]:
                annotation_field_label = _("Annotation")
            else:
                annotation_field_label = _("Gloss")
            if count_languages > 1 or language.language_code_2char not in interface_language:
                annotation_field_label += (" (%s)" % language.name)
            form.fields[annotation_field_name] = forms.CharField(label=annotation_field_label)

        if hasattr(form, 'keyword_search_field_prefix'):
            keyword_field_name = form.keyword_search_field_prefix + language.language_code_2char
            if model in [Morpheme]:
                # Morphemes have translations not senses
                keyword_field_label = _("Translations")
            else:
                keyword_field_label = _("Senses")
            if count_languages > 1 or language.language_code_2char not in interface_language:
                keyword_field_label += (" (%s)" % language.name)
            form.fields[keyword_field_name] = forms.CharField(label=keyword_field_label)

        if hasattr(form, 'lemma_search_field_prefix'):
            lemma_field_name = form.lemma_search_field_prefix + language.language_code_2char
            lemma_field_label = _("Lemma")
            if count_languages > 1 or language.language_code_2char not in interface_language:
                lemma_field_label += (" (%s)" % language.name)
            form.fields[lemma_field_name] = forms.CharField(label=lemma_field_label)

        if hasattr(form, 'annotatedsentence_search_field_prefix'):
            annotatedsentence_field_name = form.annotatedsentence_search_field_prefix + language.language_code_2char
            annotatedsentence_field_label = _("Sentence")
            if count_languages > 1 or language.language_code_2char not in interface_language:
                annotatedsentence_field_label += (" (%s)" % language.name)
            form.fields[annotatedsentence_field_name] = forms.CharField(label=annotatedsentence_field_label)


def set_up_signlanguage_dialects_fields(view, form):
    """
    Set up the sign language and dialect fields of the form.
    This is done dynamically since they depend on the selected datasets.
    Called from get_context_data method of the view
    :form: GlossSearchForm
    :view: GlossListView, SenseListView
    """
    selected_datasets = get_selected_datasets(view.request)
    field_label_signlanguage = gettext("Sign Language")
    field_label_dialects = gettext("Dialect")
    form.fields['signlanguage'] = forms.ModelMultipleChoiceField(label=field_label_signlanguage,
                                                                 queryset=SignLanguage.objects.filter(
                                                                 dataset__in=selected_datasets).distinct())

    form.fields['dialect'] = forms.ModelMultipleChoiceField(label=field_label_dialects,
                                                            queryset=Dialect.objects.filter(
                                                            signlanguage__dataset__in=selected_datasets))


def legitimate_search_form_url_parameter(searchform, get_key):

    if not searchform:
        return False

    if get_key in searchform.fields.keys():
        return True

    return False


def queryset_glosssense_from_get(model, formclass, searchform, GET, qs):
    """
    Function used by both GlossListView and SenseListView
    Called from get_queryset
    The gloss_prefix is used for SenseListView to access the gloss since it queries over GlossSense
    :form: GlossSearchForm, FocusGlossSearchForm
    :view: GlossListView, SenseListView, MinimalPairsListView
    :model: Gloss, GlossSense
    """
    if not searchform:
        return qs
    search_form_fields = list(searchform.fields.keys())
    gloss_prefix = 'gloss__' if model in [GlossSense, AnnotatedGloss] else ''
    text_filter = 'iregex' if USE_REGULAR_EXPRESSIONS else 'icontains'
    for get_key, get_value in GET.items():
        if get_value in ['', '0']:
            continue
        if get_key.endswith('[]'):
            if not get_value:
                continue
            # multiple select
            field = get_key[:-2]
            vals = GET.getlist(get_key)
            if field not in search_form_fields or not vals:
                continue
            values = convert_getlist_values_to_machine_values_list(model, searchform, field, vals)
            if field in ['sentenceType']:
                continue
            if field in ['dialect', 'semField', 'derivHist']:
                query_filter = gloss_prefix + field + '__in'
                qs = qs.filter(**{query_filter: values}).distinct()
            elif field in ['signlanguage']:
                query_filter = gloss_prefix + 'lemma__dataset__signlanguage__in'
                qs = qs.filter(**{query_filter: values}).distinct()
            elif field in ['definitionRole']:
                values = coerce_values_to_numbers(vals)
                definitions_with_this_role = Definition.objects.filter(role__machine_value__in=values)
                pks_for_glosses_with_these_definitions = [definition.gloss.pk for definition in definitions_with_this_role]
                query_filter = gloss_prefix + 'pk__in'
                qs = qs.filter(**{query_filter: pks_for_glosses_with_these_definitions})
            elif field in ['hasComponentOfType']:
                values = coerce_values_to_numbers(vals)
                morphdefs_with_correct_role = MorphologyDefinition.objects.filter(role__machine_value__in=values)
                pks_for_glosses_with_morphdefs = [morphdef.parent_gloss.pk for morphdef in morphdefs_with_correct_role]
                query_filter = gloss_prefix + 'pk__in'
                qs = qs.filter(**{query_filter: pks_for_glosses_with_morphdefs})
            elif field in ['mrpType']:
                values = coerce_values_to_numbers(vals)
                target_morphemes = [m.id for m in Morpheme.objects.filter(mrpType__machine_value__in=values)]
                query_filter = gloss_prefix + 'id__in'
                qs = qs.filter(**{query_filter: target_morphemes})
            elif field in ['hasRelation']:
                values = coerce_values_to_numbers(vals)
                relations_with_this_role = Relation.objects.filter(role_fk__machine_value__in=values)
                pks_for_glosses_with_correct_relation = [relation.source.pk for relation in relations_with_this_role]
                query_filter = gloss_prefix + 'pk__in'
                qs = qs.filter(**{query_filter: pks_for_glosses_with_correct_relation})
            elif field in ['tags']:
                values = coerce_values_to_numbers(vals)
                morphemes_with_tag = list(
                    TaggedItem.objects.filter(tag__id__in=values).values_list('object_id', flat=True))
                query_filter = gloss_prefix + 'id__in'
                qs = qs.filter(**{query_filter: morphemes_with_tag})
            else:
                values = convert_getlist_values_to_machine_values_list(Gloss, searchform, field, vals)
                query_filter = gloss_prefix + field + '__machine_value__in'
                qs = qs.filter(**{query_filter: values})
        elif not legitimate_search_form_url_parameter(searchform, get_key):
            continue
        elif get_key.startswith(formclass.gloss_search_field_prefix):
            language_code_2char = get_key[len(formclass.gloss_search_field_prefix):]
            language = Language.objects.filter(language_code_2char=language_code_2char).first()
            query_filter_annotation_text = gloss_prefix + 'annotationidglosstranslation__text__' + text_filter
            query_filter_language = gloss_prefix + 'annotationidglosstranslation__language'
            qs = qs.filter(**{query_filter_annotation_text: get_value,
                              query_filter_language: language})
            continue
        elif get_key.startswith(formclass.lemma_search_field_prefix):
            language_code_2char = get_key[len(formclass.lemma_search_field_prefix):]
            language = Language.objects.filter(language_code_2char=language_code_2char).first()
            query_filter_lemma_text = gloss_prefix + 'lemma__lemmaidglosstranslation__text__' + text_filter
            query_filter_language = gloss_prefix + 'lemma__lemmaidglosstranslation__language'
            qs = qs.filter(**{query_filter_lemma_text: get_value,
                              query_filter_language: language})
            continue
        elif get_key.startswith(formclass.keyword_search_field_prefix):
            language_code_2char = get_key[len(formclass.keyword_search_field_prefix):]
            language = Language.objects.filter(language_code_2char=language_code_2char).first()
            query_filter_sense_text = gloss_prefix + 'translation__translation__text__' + text_filter
            query_filter_language = gloss_prefix + 'translation__language'
            # for some reason, distinct is needed here
            qs = qs.filter(**{query_filter_sense_text: get_value,
                              query_filter_language: language}).distinct()
            continue
        elif searchform.fields[get_key].widget.input_type in ['text']:
            if get_key in ['search', 'sortOrder', 'translation']:
                continue
            elif get_key in ['morpheme']:
                # Filter all glosses that contain this morpheme in their simultaneous morphology
                try:
                    selected_morpheme = Morpheme.objects.get(pk=int(get_value))
                    potential_pks = [appears.parent_gloss.pk for appears
                                     in SimultaneousMorphologyDefinition.objects.filter(morpheme=selected_morpheme)]
                except (ObjectDoesNotExist, ValueError):
                    potential_pks = []
                query_filter = gloss_prefix + 'pk__in'
                qs = qs.filter(**{query_filter: potential_pks})
            elif get_key in ['definitionContains']:
                definitions_with_this_text = Definition.objects.filter(text__icontains=get_value)
                pks_for_glosses_with_these_definitions = [definition.gloss.pk for definition in
                                                          definitions_with_this_text]
                query_filter = gloss_prefix + 'pk__in'
                qs = qs.filter(**{query_filter: pks_for_glosses_with_these_definitions})
            elif get_key in ['relation']:
                potential_targets = Gloss.objects.filter(annotationidglosstranslation__text__icontains=get_value)
                relations = Relation.objects.filter(target__in=potential_targets)
                potential_pks = [relation.source.pk for relation in relations]
                query_filter = gloss_prefix + 'pk__in'
                qs = qs.filter(**{query_filter: potential_pks})
            elif get_key in ['relationToForeignSign']:
                relations = RelationToForeignSign.objects.filter(gloss__archived__exact=False,
                                                                 other_lang_gloss__icontains=get_value)
                potential_pks = [relation.gloss.pk for relation in relations]
                qs = qs.filter(pk__in=potential_pks)
                query_filter = gloss_prefix + 'pk__in'
                qs = qs.filter(**{query_filter: potential_pks})
            elif get_key in ['createdBy']:
                first_name = gloss_prefix + 'creator__first_name__icontains'
                last_name = gloss_prefix + 'creator__last_name__icontains'
                qs = qs.filter(Q(**{first_name: get_value}) | Q(**{last_name: get_value}))
            else:
                # normal text field
                query_filter = gloss_prefix + get_key + '__icontains'
                qs = qs.filter(**{query_filter: get_value})
                continue

        elif searchform.fields[get_key].widget.input_type in ['date']:
            created_before_date, created_after_date = get_date_range_from_date_input(get_value)
            query_filter = gloss_prefix + 'creationDate__range'
            if get_key == 'createdBefore':
                qs = qs.filter(**{query_filter: (EARLIEST_GLOSS_CREATION_DATE, created_before_date)})
            elif get_key == 'createdAfter':
                qs = qs.filter(**{query_filter: (created_after_date, DT.datetime.now())})
        elif searchform.fields[get_key].widget.input_type in ['select']:
            if get_key in ['hasphonologicalvariations']:
                gloss_ids_with_phonological_variations = PhonologicalVariation.objects.values_list('gloss_id',
                                                                                                   flat=True).distinct()
                if get_value == PhonologicalVariationFilter.HAS_VARIATION.value:
                    qs = qs.filter(pk__in=gloss_ids_with_phonological_variations)
                elif get_value == PhonologicalVariationFilter.NO_VARIATION.value:
                    qs = qs.exclude(pk__in=gloss_ids_with_phonological_variations)
                continue
            elif get_key in ['hasmultiplesenses']:
                if get_value == '2':
                    multiple_senses = [gsv['gloss'] for gsv in GlossSense.objects.values(
                        'gloss').annotate(Count('id')).filter(id__count__gt=1)]
                else:
                    multiple_senses = [gsv['gloss'] for gsv in GlossSense.objects.values(
                        'gloss').annotate(Count('id')).filter(id__count=1)]
                query_filter = gloss_prefix + 'id__in'
                qs = qs.filter(**{query_filter: multiple_senses})
                continue
            elif get_key in ['hasannotatedsentences']:
                glosses_with_annotated_sentences = [gsv['gloss'] for gsv in AnnotatedGloss.objects.values('gloss')]
                query_filter = gloss_prefix + 'id__in'
                if get_value == '2':
                    qs = qs.filter(**{query_filter: glosses_with_annotated_sentences})
                else:
                    qs = qs.exclude(**{query_filter: glosses_with_annotated_sentences})
                continue
            elif get_key in ['hasothermedia']:
                pks_for_glosses_with_othermedia = [om.parent_gloss.pk for om in OtherMedia.objects.all()]
                query_filter = gloss_prefix + 'pk__in'
                if get_value == '2':  # We only want glosses with other media
                    qs = qs.filter(**{query_filter: pks_for_glosses_with_othermedia})
                else:  # We only want glosses without other media
                    qs = qs.exclude(**{query_filter: pks_for_glosses_with_othermedia})
                continue
            elif get_key in ['hasRelationToForeignSign']:
                pks_for_glosses_with_relations = [relation.gloss.pk
                                                  for relation in RelationToForeignSign.objects.filter(gloss__archived__exact=False)]
                query_filter = gloss_prefix + 'pk__in'
                if get_value == '2':  # glosses with a relation to a foreign sign
                    qs = qs.filter(**{query_filter: pks_for_glosses_with_relations})
                else:  # glosses without a relation to a foreign sign
                    qs = qs.exclude(**{query_filter: pks_for_glosses_with_relations})
                continue
            elif get_key in ['isablend']:
                pks_for_gloss_blends = [blemorph.parent_gloss.pk
                                        for blemorph in BlendMorphology.objects.filter(parent_gloss__archived__exact=False,
                                                                                       glosses__archived__exact=False)]
                query_filter = gloss_prefix + 'pk__in'
                if get_value == '2':  # glosses that are blends
                    qs = qs.filter(**{query_filter: pks_for_gloss_blends})
                else:  # glosses that are not blends
                    qs = qs.exclude(**{query_filter: pks_for_gloss_blends})
                continue
            elif get_key in ['ispartofablend']:
                pks_for_glosses_of_blends = [blemorph.glosses.pk
                                             for blemorph in BlendMorphology.objects.filter(parent_gloss__archived__exact=False,
                                                                                            glosses__archived__exact=False)]
                query_filter = gloss_prefix + 'pk__in'
                if get_value == '2':  # glosses that are part of blends
                    qs = qs.filter(**{query_filter: pks_for_glosses_of_blends})
                else:  # glosses that are not part of blends
                    qs = qs.exclude(**{query_filter: pks_for_glosses_of_blends})
                continue
            elif get_key in ['inWeb', 'repeat', 'altern', 'isNew', 'excludeFromEcv']:
                val = get_value == '2'
                key = gloss_prefix + get_key + '__exact'
            elif get_key in ['hasvideo', 'hasnmevideo']:
                # this is done in a separate function
                continue
            elif get_key in ['defspublished']:
                val = get_value == '2'
                key = gloss_prefix + 'definition__published'
            elif get_key in ['weakdrop', 'weakprop',
                             'domhndsh_letter', 'domhndsh_number', 'subhndsh_letter', 'subhndsh_number']:
                key = gloss_prefix + get_key + '__exact'
                val = {'0': '', '1': None, '2': True, '3': False}.get(get_value, '')
            elif get_key in get_multiselect_fieldnames():
                # field can be a model field that is multiselect but without the brackets
                continue
            else:
                print('1102. Gloss/GlossSense Search input type select fall through: ', get_key, get_value)
                continue

            kwargs = {key: val}
            qs = qs.filter(**kwargs)
        else:
            # everything should already be taken care of
            print('1109. Gloss/GlossSense Search input type fall through: ', get_key, get_value,
                  searchform.fields[get_key].widget.input_type)

    return qs


def queryset_sentences_from_get(searchform, GET, qs):
    # this function is used by SenseListView get_queryset
    """
    Function used by SenseListView
    Called from get_queryset
    :form: SentenceForm
    :view: SenseListView
    :model: GlossSense
    """
    if not searchform:
        return qs
    for get_key, get_value in GET.items():
        if get_key.endswith('[]'):
            if not get_value:
                continue
            # multiple select
            field = get_key[:-2]
            vals = GET.getlist(get_key)
            if field not in searchform.fields.keys() or not vals:
                continue
            values = convert_getlist_values_to_machine_values_list(GlossSense, searchform, field, vals)
            if field == 'sentenceType':
                sentences_with_this_type = ExampleSentence.objects.filter(sentenceType__machine_value__in=values)
                qs = qs.filter(sense__exampleSentences__in=sentences_with_this_type).distinct()
        elif get_key not in searchform.fields.keys() \
                or get_value in ['', '0']:
            continue
        elif searchform.fields[get_key].widget.input_type in ['text']:
            if get_key in ['sentenceContains']:
                sentence_translations_with_this_text = ExampleSentenceTranslation.objects.filter(
                    text__icontains=get_value)
                sentences_with_this_text = [est.examplesentence for est in sentence_translations_with_this_text]
                qs = qs.filter(sense__exampleSentences__in=sentences_with_this_text).distinct()
        elif searchform.fields[get_key].widget.input_type in ['select']:
            if get_key in ['negative']:
                sentences_with_negative_type = ExampleSentence.objects.filter(negative__exact=True)
                sentences_with_other_type = ExampleSentence.objects.filter(negative__exact=False)
                if get_value == 'yes':  # only senses with negative sentences
                    qs = qs.filter(sense__exampleSentences__in=sentences_with_negative_type).distinct()
                else:  # only senses sentences that are not negative
                    qs = qs.filter(sense__exampleSentences__in=sentences_with_other_type).distinct()
    return qs


def queryset_annotatedgloss_from_get(searchform, GET, qs):
    # this function is used by AnnotatedGlossListView get_queryset
    """
    Function used by AnnotatedGlossListView
    Called from get_queryset
    :form: AnnotatedGlossForm
    :view: AnnotatedGlossListView
    :model: AnnotatedGloss
    """
    if not searchform:
        return qs
    search_form_fields = list(searchform.fields.keys())
    for get_key, get_value in GET.items():
        if get_key.endswith('[]'):
            # no multi-select search fields
            continue
        elif get_key not in search_form_fields or get_value in ['', '0']:
            continue
        elif searchform.fields[get_key].widget.input_type in ['text']:
            if get_key in ['annotatedSentenceContains']:
                sentence_translations_with_this_text = AnnotatedSentenceTranslation.objects.filter(
                    text__icontains=get_value)
                sentences_with_this_text = [est.annotatedsentence.id for est in sentence_translations_with_this_text]
                qs = qs.filter(annotatedsentence__id__in=sentences_with_this_text).distinct()
        elif searchform.fields[get_key].widget.input_type in ['select']:
            if get_key in ['isRepresentative']:
                sentences_with_negative_type = AnnotatedGloss.objects.filter(isRepresentative__exact=True)
                sentences_with_other_type = AnnotatedGloss.objects.filter(isRepresentative__exact=False)
                if get_value == 'yes':  # only annotated glosses that are representative
                    qs = qs.filter(id__in=sentences_with_negative_type).distinct()
                else:  # only annotated glosses that are not representative
                    qs = qs.filter(id__in=sentences_with_other_type).distinct()
    return qs


def query_parameters_from_get(model, searchform, GET, query_parameters):
    """
    Function to collect non-empty search fields from GET
    Called from get_queryset
    :form: GlossSearchForm, SentenceForm, AnnotatedSentenceSearchForm
    :view: GlossListView, SenseListView, AnnotatedGlossListView
    :model: Gloss, GlossSense, AnnotatedGloss, AnnotatedSentence, ExampleSentence
    """
    if not searchform:
        return query_parameters
    search_form_fields = list(searchform.fields.keys())
    available = get_available_url_parameters_for_template(searchform)
    for get_key, get_value in GET.items():
        if get_value in ['', '0']:
            continue
        if get_key.endswith('[]'):
            field = get_key[:-2]
            vals = GET.getlist(get_key)
            if field not in search_form_fields or not vals:
                continue
            values = convert_getlist_values_to_machine_values_list(model, searchform, field, vals, coerce=False)
            if not values:
                continue
            query_parameters[get_key] = values
        elif get_key == 'glossids':
            list_of_ids = filter_gloss_ids_of_textarea(get_value)
            if list_of_ids:
                query_parameters[get_key] = list_of_ids
        elif get_key not in available:
            continue
        elif searchform.fields[get_key].widget.input_type == 'select':
            search_form_choices = list(dict(searchform.fields[get_key].widget.choices).keys())
            if get_key in HANDEDNESS_ARTICULATION_FIELDS + HANDSHAPE_ETYMOLOGY_FIELDS:
                if not re.match(r"^[1-9]\d*$", get_value) or int(get_value) not in search_form_choices:
                    continue
                query_parameters[get_key] = get_value
            elif get_value in search_form_choices:
                query_parameters[get_key] = get_value
        else:
            query_parameters[get_key] = get_value
    return query_parameters
