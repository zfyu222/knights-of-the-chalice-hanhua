"""Lossless occurrence identity and source-bound resolutions for legacy deduped CSVs.

No semantic votes or model results are generated here. New extractions retain one
record per resource field. Legacy projects may reuse an evidenced approved term
at an explicitly enumerated occurrence, without changing other uses of a word.
"""
import csv
import hashlib
import json
from pathlib import Path


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def text_sha(value):
    return hashlib.sha256(value.encode('utf-8')).hexdigest()


def column(path):
    with Path(path).open(encoding='utf-8-sig', newline='') as f:
        rows = list(csv.reader(f))
    if any(len(row) != 1 for row in rows):
        raise ValueError('Single-column CSV required')
    return [row[0] for row in rows]


def locator(resource, entry_id, field):
    resource = resource.replace('\\', '/')
    if (resource.startswith('/') or ':' in resource or '..' in resource.split('/')
            or '#' in resource or not resource or entry_id is None or not str(entry_id) or '/' in str(entry_id)
            or '#' in str(entry_id) or field not in ('DefaultText', 'FemaleText')):
        raise ValueError('Invalid stringtable resource locator')
    return f'{resource}#ID={entry_id}/{field}'


def export_occurrences(rows, source_csv, mapping_path):
    """Engine adapters supply stable resource locators; equal text stays separate."""
    source_csv, mapping_path = Path(source_csv), Path(mapping_path)
    if source_csv.exists() or mapping_path.exists():
        raise FileExistsError('Do not overwrite extraction or translation progress')
    texts, records, seen = [], [], set()
    for row in rows:
        key, source = row['resource'], row['source']
        if not isinstance(key, str) or not key or key in seen:
            raise ValueError('Missing or duplicate occurrence locator')
        if not isinstance(source, str) or not source.strip():
            raise ValueError('Nonempty source text required')
        seen.add(key)
        texts.append(source)
        records.append(dict(ordinal=len(texts), resource=key, source_sha256=text_sha(source)))
    source_csv.parent.mkdir(parents=True, exist_ok=True)
    mapping_path.parent.mkdir(parents=True, exist_ok=True)
    with source_csv.open('x', encoding='utf-8', newline='') as f:
        csv.writer(f).writerows([text] for text in texts)
    mapping_path.write_text(json.dumps(dict(schema_version=1, source_sha256=sha(source_csv),
        records=records), ensure_ascii=False, indent=2)+'\n', encoding='utf-8')
    return len(records)


class ResourceResolver:
    def __init__(self, source_csv, translated_csv, *, mapping_path=None, resolutions_path=None):
        self.source_csv = Path(source_csv)
        self.sources, self.targets = column(source_csv), column(translated_csv)
        if len(self.sources) != len(self.targets):
            raise ValueError('Source/translation record count mismatch')
        self.mapping, self.scoped, self.scoped_resources, self.seen = {}, {}, {}, set()
        self.legacy = {}
        if mapping_path and Path(mapping_path).exists():
            data = json.loads(Path(mapping_path).read_text(encoding='utf-8'))
            self._header(data)
            ordinals = set()
            for row in data['records']:
                n = row['ordinal']
                if type(n) is not int or not 1 <= n <= len(self.sources) or n in ordinals:
                    raise ValueError('Invalid or duplicate occurrence ordinal')
                key = row['resource']
                if not isinstance(key,str) or not key or key in self.mapping:
                    raise ValueError('Invalid or duplicate resource occurrence')
                if row['source_sha256'] != text_sha(self.sources[n-1]):
                    raise ValueError('Occurrence source changed')
                ordinals.add(n)
                self.mapping[key] = n-1
            if ordinals != set(range(1,len(self.sources)+1)):
                raise ValueError('Occurrence mapping does not cover source CSV')
        else:
            for source,target in zip(self.sources,self.targets):
                normalized = source.replace('\r\n','\n').replace('\r','\n')
                if normalized in self.legacy and self.legacy[normalized] != target:
                    raise ValueError('Different translations require occurrence mapping')
                self.legacy[normalized] = target
        self.resolutions_path = Path(resolutions_path) if resolutions_path else None
        if self.resolutions_path and self.resolutions_path.exists():
            data = json.loads(self.resolutions_path.read_text(encoding='utf-8'))
            self._header(data)
            for row in data['records']:
                n = row['ordinal']
                if type(n) is not int or not 1 <= n <= len(self.sources):
                    raise ValueError('Invalid resolution ordinal')
                source = self.sources[n-1]
                normalized = source.replace('\r\n','\n').replace('\r','\n')
                if row['source_sha256'] != text_sha(source) or normalized in self.scoped:
                    raise ValueError('Resolution source changed or duplicate source')
                if row['default_translation'] != self.targets[n-1]:
                    raise ValueError('Resolution default translation changed; revalidate all occurrences')
                choices = {}
                for item in row['occurrences']:
                    key = item['resource']
                    if not isinstance(key,str) or not key or key in choices or not item.get('reason'):
                        raise ValueError('Duplicate occurrence or missing semantic evidence')
                    if key in self.scoped_resources:
                        raise ValueError('Resource assigned to multiple source resolutions')
                    target = item['translation']
                    if not isinstance(target,str) or not target:
                        raise ValueError('Empty occurrence translation')
                    if target != self.targets[n-1]:
                        self._approved_term(item.get('approved_term'), source, target)
                    choices[key] = target
                    self.scoped_resources[key] = normalized
                if not choices:
                    raise ValueError('Resolution has no occurrences')
                self.scoped[normalized] = choices

    def _header(self, data):
        if data.get('schema_version') != 1 or data.get('source_sha256') != sha(self.source_csv):
            raise ValueError('Occurrence manifest schema/source CSV changed')

    def _approved_term(self, evidence, source, target):
        if not isinstance(evidence,dict):
            raise ValueError('Scoped variant needs an existing approved glossary term')
        relative = Path(evidence['path'])
        if relative.is_absolute() or '..' in relative.parts:
            raise ValueError('Glossary evidence must be project-relative')
        file = self.source_csv.parent/relative
        if sha(file) != evidence['sha256']:
            raise ValueError('Approved glossary evidence changed')
        glossary = json.loads(file.read_text(encoding='utf-8'))
        if not any(row.get('source') == source and row.get('recommended_translation') == target
                   for table in ('characters','terms') for row in glossary.get(table,[])):
            raise ValueError('Scoped translation is not the approved term')

    def resolve(self, resource, source):
        if resource in self.seen:
            raise ValueError('Duplicate field encountered during repack: '+resource)
        self.seen.add(resource)
        normalized = source.replace('\r\n','\n').replace('\r','\n')
        if resource in self.scoped_resources and self.scoped_resources[resource] != normalized:
            raise ValueError('Source changed at resolved occurrence: '+resource)
        if self.mapping:
            if resource not in self.mapping:
                raise ValueError('New/unmapped occurrence: '+resource)
            index = self.mapping[resource]
            if source.replace('\r\n','\n').replace('\r','\n') != self.sources[index].replace('\r\n','\n').replace('\r','\n'):
                raise ValueError('Source changed at occurrence: '+resource)
            target = self.targets[index]
        else:
            target = self.legacy.get(source.replace('\r\n','\n').replace('\r','\n'))
            if target is None:
                raise ValueError('Unmapped source at '+resource)
        # New occurrences of a confirmed ambiguous source must not inherit a
        # fallback: each use needs explicit evidence for its intended meaning.
        if normalized in self.scoped:
            if resource not in self.scoped[normalized]:
                raise ValueError('Unresolved use of ambiguous source: '+resource)
            target = self.scoped[normalized][resource]
        return target

    def finish(self):
        expected = set(self.mapping)
        expected.update(key for choices in self.scoped.values() for key in choices)
        if expected-self.seen:
            raise ValueError('Missing source occurrences: '+repr(sorted(expected-self.seen)))


def project_resolutions(project, source_csv, translated_csv):
    project = Path(project)
    if Path(source_csv).with_suffix('.context.json').exists() and not Path(source_csv).with_suffix('.mapping.json').exists():
        raise ValueError('Occurrence extraction mapping is missing; no text-only fallback')
    return ResourceResolver(source_csv,translated_csv,
        mapping_path=Path(source_csv).with_suffix('.mapping.json'),
        resolutions_path=project/'TranslateFiles/config/resource_translation_resolutions.json')


def quality_binding(project):
    """Changing occurrence identity or decisions invalidates cached approval."""
    project = Path(project)
    files = list(project.glob('*_text.mapping.json'))
    resolution = project/'TranslateFiles/config/resource_translation_resolutions.json'
    if resolution.exists(): files.append(resolution)
    return {path.relative_to(project).as_posix():sha(path) for path in sorted(files)}
