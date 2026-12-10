
from django.http import JsonResponse

from signbank.dictionary.models import (FieldChoice, Gloss, Handshape,
                                        Dialect, SemanticField, DerivationHistory)


def semField_ajax_complete(request, prefix):
    """Return a list of semantic field choices matching the search term"""
    qs = SemanticField.objects.filter(name__istartswith=prefix).order_by('name')

    result = []
    for f in qs:
        result.append({'name': f.name, 'machine_value': f.machine_value})

    return JsonResponse(result, safe=False)


def fieldchoice_ajax_complete(request, field, prefix):
    """Return a list of field choices matching the search term"""
    dark_mode = False
    if 'dark_mode' in request.session.keys():
        dark_mode = request.session['dark_mode'] == 'True'
    qs = FieldChoice.objects.filter(field__iexact=field).distinct().order_by('name')
    qs = qs.filter(name__istartswith=prefix)

    result = []
    for f in qs:
        if dark_mode and f.field_color in ['ffffff', '#ffffff']:
            result += [{'name': f'{f.name}', 'machine_value': f.machine_value,
                        'color': '#000000'}]
        else:
            result += [{'name': f'{f.name}', 'machine_value': f.machine_value,
                        'color': f.field_color if f.field_color[0] == '#' else f'#{f.field_color}'}]

    return JsonResponse(result, safe=False)


def domhndsh_ajax_complete(request, prefix):
    """Return a list of handshapes matching the search term
    as a JSON structure suitable for typeahead."""
    dark_mode = False
    if 'dark_mode' in request.session.keys():
        dark_mode = request.session['dark_mode'] == 'True'

    qs = Handshape.objects.filter(name__istartswith=prefix).order_by('name')

    result = []
    for g in qs:
        if dark_mode and g.field_color in ['ffffff', '#ffffff']:
            result += [{'name': f'{g.name}', 'machine_value': g.machine_value,
                        'color': '#000000'}]
        else:
            result += [{'name': f'{g.name}', 'machine_value': g.machine_value,
                        'color': g.field_color if g.field_color[0] == '#' else f'#{g.field_color}'}]


    return JsonResponse(result, safe=False)


def subhndsh_ajax_complete(request, prefix):
    """Return a list of handshapes matching the search term
    as a JSON structure suitable for typeahead."""
    dark_mode = False
    if 'dark_mode' in request.session.keys():
        dark_mode = request.session['dark_mode'] == 'True'

    qs = Handshape.objects.filter(name__istartswith=prefix).order_by('name')

    result = []
    for g in qs:
        if dark_mode and g.field_color in ['ffffff', '#ffffff']:
            result += [{'name': f'{g.name}', 'machine_value': g.machine_value,
                        'color': '#000000'}]
        else:
            result += [{'name': f'{g.name}', 'machine_value': g.machine_value,
                        'color': g.field_color if g.field_color[0] == '#' else f'#{g.field_color}'}]


    return JsonResponse(result, safe=False)


def derivHist_ajax_complete(request, prefix):
    """Return a list of derivation history choices matching the search term"""
    qs = DerivationHistory.objects.filter(name__istartswith=prefix).order_by('name')

    result = []
    for f in qs:
        result.append({'name': f.name, 'machine_value': f.machine_value})

    return JsonResponse(result, safe=False)

def dialect_ajax_complete(request, datasetid, prefix):
    """Return a list of derivation history choices matching the search term"""
    qs = Dialect.objects.filter(signlanguage__dataset__id=datasetid).order_by('name')
    qs = qs.filter(name__istartswith=prefix)

    result = []
    for f in qs:
        result.append({'name': f'{f.signlanguage.name}/{f.name}', 'machine_value': f.pk})

    return JsonResponse(result, safe=False)
