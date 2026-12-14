from signbank.settings.server_specific.default import *

ROOT = '/home/micha/docs/ru/signbank/global-signbank/'
BASE_DIR = 'repo-global-signbank/'

ADMINS = [('admin', 'admin@example.com')]
LANGUAGE_NAME = 'Global'
COUNTRY_NAME = 'Netherlands'
SIGNBANK_VERSION_CODE = 'global'
URL = 'http://localhost'
ALLOWED_HOSTS=["127.0.0.1","localhost","127.0.0.2"]

EAF_FILES_LOCATION = 'corpus-ngt/eaf/'
METADATA_LOCATION = 'CNGT_MetadataEnglish_OtherResearchers.csv'


LANGUAGES = (
  ('en', gettext('English')),
  ('nl', gettext('Dutch')),
  ('zh-hans', gettext('Chinese')),
)

LANGUAGES_LANGUAGE_CODE_3CHAR = (
    ('en', 'eng'),
    ('nl', 'nld'),
    ('zh-hans', 'zho'),
    ('he', 'heb'),
    ('ar', 'ara'),
)

INTERFACE_LANGUAGE_SHORT_NAMES = ['EN','NL','官话','עִברִית','عربى']
MODELTRANSLATION_LANGUAGES = ['en','nl','zh-hans',
                              'he', 'ar'
                                ]

WRITABLE_FOLDER = 'writable/'

#Database settings
DATABASES = {'default':
                {
                    'ENGINE': 'django.db.backends.sqlite3',
                    'NAME': 'database/signbank.db',
                    'TEST': {
                        'NAME': 'database/test-signbank.db',
                    }
                },
                "audit": {
                    'ENGINE': 'django.db.backends.sqlite3',
                    'NAME': 'database/audit.db',
                    'TEST': {
                        'NAME': 'database/test-audit.db',
                    }
                },
            }

DATABASE_ROUTERS = ["signbank.dbrouters.AuditRouter"]

USE_REGULAR_EXPRESSIONS = True

ECV_FILE = ECV_FOLDER+'ngt.ecv'
ECV_SETTINGS = {
    'include_phonology_and_frequencies': True,

    'description_fields': ['handedness', 'domhndsh', 'subhndsh', 'handCh', 'locprim', 'relOriMov', 'movDir', 'movSh',
                           'tokNo', 'tokNoSgnr'],

    # The order of languages matters as the first will
    # be treated as default by ELAN
    'languages': [
        {
            'id': 'nld',
            'description': 'De glossen-CV voor het CNGT (RU)',
            'annotation_idgloss_fieldname': 'annotationidglosstranslation_nl',
            'attributes': {
                'LANG_DEF': 'http://cdb.iso.org/lg/CDB-00138580-001',
                'LANG_ID': 'nld',
                'LANG_LABEL': 'Dutch (nld)'
            }
        },
        {
            'id': 'eng',
            'description': 'The glosses CV for the CNGT (RU)',
            'annotation_idgloss_fieldname': 'annotationidglosstranslation_en',
            'attributes': {
                'LANG_DEF': 'http://cdb.iso.org/lg/CDB-00138502-001',
                'LANG_ID': 'eng',
                'LANG_LABEL': 'English (eng)'
            }
        },
    ]
}

#Settings for the default dataset
DEFAULT_DATASET = 'Nederlandse Gebarentaal'
DEFAULT_DATASET_ACRONYM = 'NGT'
DEFAULT_DATASET_LANGUAGE_ID = 1
DEFAULT_DATASET_PK = 1
TEST_DATASET_ACRONYM = 'TESTDB'

FREQUENCY_CATEGORIES = ['Occurences', 'Signers']

FREQUENCY_REGIONS = ['Amsterdam', 'Voorburg', 'Rotterdam', 'Gestel', 'Groningen', 'Other']

TMP_DIR = '../writable/tmp'
FILE_UPLOAD_MAX_MEMORY_SIZE = 5242880 # 5 MB

#temp experiment
SWITCH_TO_MYSQL = False 

if SWITCH_TO_MYSQL:
    DATABASES = {'default': {
        'ENGINE': 'django.db.backends.mysql',
        'OPTIONS': 'mysql.conf',
        'TEST': {'NAME':'sigbank_test'}
    }}
# SECRET_KEY="vu43ra23e3w4"
SECRET_KEY="change_me"
CSRF_TRUSTED_ORIGINS = ["https://127.0.0.1","https://localhost", "http://127.0.0.2:8000"]

WORDNET_USERNAME = 'signbank@cls.ru.nl'
WORDNET_PASSWORD = 'memberpolltourist0481'

DEBUG = True

WORDNET_USERNAME = 'signbank@cls.ru.nl'
WORDNET_PASSWORD = 'memberpolltourist0481'

DEBUG_EMAILS_ON=True

DEBUG_VIDEOS=True