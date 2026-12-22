"""Integrity checks against a small corpus, independent of the published entries."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import check_network


class NetworkChecks(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        root_patch = patch.object(check_network, 'ROOT', self.root)
        root_patch.start()
        self.addCleanup(root_patch.stop)
        self.write('people/author.md', {
            'id': 'person.author', 'type': 'person', 'status': 'navigation-entry',
        }, '# Author\n\n## Proposals\n\n- [Second](../proposals/second.md)\n\n'
           '## Sources\n\n- [Work](../sources/work.md)\n')
        self.write('people/speaker.md', {
            'id': 'person.speaker', 'type': 'person', 'status': 'navigation-entry',
        }, '# Speaker\n\n## Proposals\n\n- [First](../proposals/first.md)\n')
        self.write('sources/work.md', {
            'id': 'source.work', 'type': 'source', 'status': 'passages-inspected',
            'contributor': 'person.author', 'url': 'https://example.com/work',
        }, '# Work\n\nContributor: [Author](../people/author.md).\n\n'
           '## Selected passages\n\n- [First](../proposals/first.md)\n'
           '- [Second](../proposals/second.md)\n')
        self.write('concepts/example.md', {
            'id': 'concept.example', 'type': 'concept', 'status': 'provisional',
            'senses': {'first': 'first-meaning', 'second': 'second-meaning'},
        }, '# Example\n\n## First meaning\n\n[First](../proposals/first.md)\n\n'
           '## Second meaning\n\n[First](../proposals/first.md)\n\n[Second](../proposals/second.md)\n')
        for name, contributor, meanings in (
                ('first', 'speaker', ['first-meaning', 'second-meaning']),
                ('second', 'author', ['second-meaning'])):
            links = [f'../concepts/example.md#{meaning}' for meaning in meanings]
            self.write(f'proposals/{name}.md', {
                'id': f'proposal.{name}', 'type': 'proposal', 'status': 'draft',
                'attribution': 'editorial-reconstruction',
                'contributor': f'person.{contributor}', 'source': 'source.work',
                'relations': [{'type': 'uses-sense', 'target': link, 'status': 'editorial-mapping'} for link in links],
            }, f'# {name.title()}\n\n## Short version\n\nA short interpretation.\n\n'
               '## Context and limits\n\nThe relevant context.\n\n'
               f'## Source and attribution\n\n[Contributor](../people/{contributor}.md); [Work](../sources/work.md).\n\n'
               '## Concept senses\n\n' + '\n'.join(f'- [Meaning]({link})' for link in links) + '\n')

    def write(self, path, meta, body):
        file = self.root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        front = '---\n' + '\n'.join(f'{key}: {json.dumps(value)}' for key, value in meta.items()) + '\n---\n\n'
        file.write_text(front + body, encoding='utf-8')

    def change_meta(self, path, **changes):
        text = (self.root / path).read_text(encoding='utf-8')
        meta = check_network.metadata(text)
        meta.update(changes)
        self.write(path, meta, text.split('\n---\n', 1)[1].lstrip('\n'))

    def replace(self, path, old, new):
        file = self.root / path
        text = file.read_text(encoding='utf-8')
        self.assertIn(old, text)
        file.write_text(text.replace(old, new), encoding='utf-8')

    def check(self, *errors):
        output = io.StringIO()
        with redirect_stdout(output):
            result = check_network.run()
        self.assertEqual(result, 1 if errors else 0, output.getvalue())
        for error in errors:
            self.assertIn(error, output.getvalue())

    def remove_first_relation(self):
        meta = check_network.metadata((self.root / 'proposals/first.md').read_text())
        self.change_meta('proposals/first.md', relations=meta['relations'][1:])

    def test_valid_corpus_allows_a_textual_speaker_distinct_from_source_author(self):
        self.check()

    def test_coverage_counts_distinct_proposals_across_senses(self):
        output = io.StringIO()
        with redirect_stdout(output):
            result = check_network.run(report=True, min_proposals_per_concept=2)
        self.assertEqual(result, 0, output.getvalue())
        summary = json.loads(output.getvalue())
        self.assertEqual(summary['proposals_per_concept'],
                         {'min': 2, 'median': 2, 'max': 2, 'at_least_two': 1, 'at_least_three': 0})
        self.assertIn('| Example | 2 | 2 |', (self.root / 'STRUCTURAL-CHECK.md').read_text())

    def test_multiple_sense_links_cannot_satisfy_a_higher_coverage_target(self):
        output = io.StringIO()
        with redirect_stdout(output):
            result = check_network.run(min_proposals_per_concept=3)
        self.assertEqual(result, 1)
        self.assertIn('Needs at least 3 distinct proposals; found 2', output.getvalue())

    def test_sense_backlink_requires_reciprocal_relation_to_that_exact_sense(self):
        self.remove_first_relation()
        self.check('Sense first proposal link lacks a reciprocal uses-sense relation')

    def test_visible_concept_link_requires_relation_even_without_its_backlink(self):
        self.remove_first_relation()
        self.replace('concepts/example.md', '## First meaning\n\n[First](../proposals/first.md)',
                     '## First meaning\n\nA description without a proposal.')
        self.check('Concept senses link lacks a uses-sense relation: concepts/example.md#first-meaning')

    def test_concept_sense_requires_visible_reciprocal_link(self):
        self.replace('proposals/first.md', '- [Meaning](../concepts/example.md#first-meaning)\n', '')
        self.check('Machine-readable relation lacks visible link',
                   'Sense first proposal lacks a visible link to this sense')

    def test_mapped_sense_must_be_listed_in_concept_senses_not_elsewhere(self):
        link = '[Meaning](../concepts/example.md#first-meaning)'
        self.replace('proposals/first.md', '- ' + link + '\n', '')
        with (self.root / 'proposals/first.md').open('a') as file:
            file.write('\n## Other links\n\n' + link + '\n')
        self.check('Concept senses section is missing mapped sense: concepts/example.md#first-meaning')

    def test_relation_requires_declared_sense_not_just_existing_heading(self):
        meta = check_network.metadata((self.root / 'proposals/first.md').read_text())
        relations = meta['relations']
        relations[0]['target'] = '../concepts/example.md#example'
        self.change_meta('proposals/first.md', relations=relations)
        self.replace('proposals/first.md', '[Meaning](../concepts/example.md#first-meaning)',
                     '[Meaning](../concepts/example.md#example)')
        self.check('Sense mapping has no declared target')

    def test_proposal_attribution_matches_declared_source_and_contributor(self):
        self.change_meta('proposals/first.md', contributor='person.author')
        self.replace('proposals/first.md', '[Work](../sources/work.md)', '[Other](../concepts/example.md)')
        # Incidental links elsewhere do not satisfy Source and attribution.
        with (self.root / 'proposals/first.md').open('a') as file:
            file.write('\n## Other links\n\n[Author](../people/author.md) [Work](../sources/work.md)\n')
        self.check('Source and attribution must link to declared contributor: people/author.md',
                   'Source and attribution must link to declared source: sources/work.md')

    def test_source_visibly_identifies_its_declared_contributor(self):
        self.replace('sources/work.md', '[Author](../people/author.md)', '[Speaker](../people/speaker.md)')
        self.check('Source must link to declared contributor: people/author.md')

    def test_contributor_lists_match_assignments_within_the_named_sections(self):
        self.replace('people/author.md', '## Proposals', '## Other links')
        self.replace('people/speaker.md', '[First](../proposals/first.md)', '[Second](../proposals/second.md)')
        self.replace('people/author.md', '## Sources', '## Further reading')
        self.check('people/author.md: Proposals list is missing assigned record: proposals/second.md',
                   'people/author.md: Sources list is missing assigned record: sources/work.md',
                   'people/speaker.md: Proposals list is missing assigned record: proposals/first.md',
                   'people/speaker.md: Proposals list contains unassigned record: proposals/second.md')

    def test_selected_passages_matches_source_assignments(self):
        self.replace('sources/work.md', '- [First](../proposals/first.md)', '- [Speaker](../people/speaker.md)')
        with (self.root / 'sources/work.md').open('a') as file:
            file.write('\n## Other links\n\n[First](../proposals/first.md)\n')
        self.check('Selected passages list is missing assigned record: proposals/first.md',
                   'Selected passages list contains unassigned record: people/speaker.md')

    def test_core_folder_requires_front_matter_and_its_matching_type(self):
        (self.root / 'concepts/new.md').write_text('# New concept\n')
        self.change_meta('sources/work.md', type='person')
        self.check('concepts/new.md: Missing front matter for concept record',
                   'sources/work.md: Folder requires type source')

    def test_meta_pages_do_not_require_record_metadata(self):
        (self.root / 'README.md').write_text('# Reading guide\n\n[Example](concepts/example.md)\n')
        (self.root / 'templates').mkdir()
        (self.root / 'templates/PROPOSAL.md').write_text('# Proposal template\n')
        self.assertEqual(check_network.expected_type('concepts/example.md'), 'concept')
        self.assertEqual(check_network.expected_type(self.root / 'sources/work.md', self.root), 'source')
        self.assertIsNone(check_network.expected_type('templates/PROPOSAL.md'))
        self.check()

    def test_malformed_metadata_produces_errors_instead_of_crashing(self):
        self.change_meta('proposals/first.md', id=['wrong'], contributor={}, relations={})
        self.change_meta('sources/work.md', url=None)
        self.check('Missing or invalid id', 'contributor must reference an existing person ID',
                   'Relations must be a list', 'Source needs an HTTPS URL')

    def test_malformed_relation_fields_produce_errors_instead_of_crashing(self):
        self.change_meta('proposals/first.md', relations=[{'type': 'uses-sense', 'target': [], 'status': None}])
        self.check('Invalid relation: type, target, and status must be nonempty strings')

    def relate(self, kind='challenges', basis='documented', target='first.md', outgoing=None, incoming=None):
        """Relate the second proposal to the first, with visible items on both pages by default."""
        meta = check_network.metadata((self.root / 'proposals/second.md').read_text())
        relation = {'type': kind, 'target': target, 'status': 'editorial-mapping', 'basis': basis}
        self.change_meta('proposals/second.md', relations=meta['relations'] + [relation])
        label = check_network.PROPOSAL_RELATIONS.get(kind, kind)
        if outgoing is None:
            outgoing = f'- {label.capitalize()} [First]({target}) ({basis}): the second passage answers the first directly.'
        if incoming is None:
            incoming = f'- [Second](second.md) {label} this proposal ({basis}).'
        for name, item in (('second', outgoing), ('first', incoming)):
            if item:
                with (self.root / f'proposals/{name}.md').open('a') as file:
                    file.write(f'\n## Relations to other proposals\n\n{item}\n')

    def test_relation_between_proposals_is_listed_on_both_pages_and_counted(self):
        self.relate()
        output = io.StringIO()
        with redirect_stdout(output):
            result = check_network.run(report=True)
        self.assertEqual(result, 0, output.getvalue())
        summary = json.loads(output.getvalue())
        self.assertEqual(summary['proposal_relations']['by_type']['challenges'], 1)
        self.assertEqual(summary['proposal_relations']['documented'], 1)
        self.assertEqual(summary['proposal_relations']['between_contributors'], 1)
        self.assertEqual(summary['senses_used_by_several_contributors'], 1)
        report = (self.root / 'STRUCTURAL-CHECK.md').read_text()
        self.assertIn('| challenges | 1 | 0 |', report)
        self.assertIn('Relations between proposals by different contributors: 1 of 1.', report)

    def test_relation_requires_a_reciprocal_item_on_the_target(self):
        self.relate(incoming='')
        self.check('proposals/first.md: Relations to other proposals section is missing reciprocal link: proposals/second.md')

    def test_relation_items_must_state_type_basis_and_explanation(self):
        self.relate(outgoing='- Extends [First](first.md) (editorial).',
                    incoming='- [Second](second.md) agrees with this proposal (documented).')
        self.check('item for proposals/first.md must say “challenges” and “(documented)”, then explain',
                   'reciprocal item for proposals/second.md must say “challenges” and “(documented)”')

    def test_relation_explanation_must_follow_a_colon(self):
        self.relate(outgoing='- Challenges [First](first.md) (documented).')
        self.check('then explain the relation after a colon')

    def test_relation_between_proposals_needs_a_known_basis(self):
        self.relate(basis='likely')
        self.check('Relation between proposals needs basis "documented" or "editorial"')

    def test_relation_must_target_a_whole_proposal(self):
        self.relate(target='../concepts/example.md#first-meaning', incoming='')
        self.check('challenges must target a whole proposal: ../concepts/example.md#first-meaning')

    def test_only_one_relation_to_the_same_proposal(self):
        self.relate()
        self.relate(kind='agrees-with', outgoing='', incoming='')
        self.check('More than one relation to the same proposal: proposals/first.md')

    def test_proposal_cannot_relate_to_itself(self):
        meta = check_network.metadata((self.root / 'proposals/first.md').read_text())
        relation = {'type': 'extends', 'target': 'first.md', 'status': 'editorial-mapping', 'basis': 'documented'}
        self.change_meta('proposals/first.md', relations=meta['relations'] + [relation])
        with (self.root / 'proposals/first.md').open('a') as file:
            file.write('\n## Relations to other proposals\n\n- Extends [First](first.md) (documented): it repeats itself here.\n')
        self.check('A proposal cannot relate to itself')

    def test_relations_section_cannot_list_an_unrelated_proposal(self):
        with (self.root / 'proposals/first.md').open('a') as file:
            file.write('\n## Relations to other proposals\n\n- See also [Second](second.md).\n')
        self.check('Relations to other proposals links a proposal without a relation: proposals/second.md')

    def test_only_relations_between_proposals_take_a_basis(self):
        meta = check_network.metadata((self.root / 'proposals/first.md').read_text())
        meta['relations'][0]['basis'] = 'documented'
        self.change_meta('proposals/first.md', relations=meta['relations'])
        self.check('Only relations between proposals have a basis')


if __name__ == '__main__':
    unittest.main()
