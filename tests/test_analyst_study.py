from collections import Counter,defaultdict
import copy
import json
from pathlib import Path

import pytest

from research_ops.study import METHODS,assignments,calibration_cases,prepare,score,collect_exports


def key_and_ratings():
    slots=[f'R{i}' for i in range(8)]
    tasks=assignments(['C1','C2','C3','C4'],slots,19)
    key={'study_id':'synthetic-fixture','purpose':'calibration','reviewer_slots':slots,'tasks':tasks}
    ratings=[]
    for task in tasks:
        improved=task['condition']=='pure_news'
        ratings.append({'task_id':task['task_id'],'reviewer_id':task['reviewer_id'],
            'reviewer_kind':'synthetic_qa','prior_familiarity':'false','adjudicator_id':'QA-GOLD',
            'factual_claims':'2','supported_claims':'2' if improved else '1',
            'gold_changes':'2','identified_gold_changes':'2' if improved else '1',
            'abstained':'false','usefulness_1_5':'5' if improved else '3',
            'elapsed_seconds':'60' if improved else '120','comments':'Invented software fixture, never human evidence'})
    return key,ratings


def test_counterbalance_has_two_ratings_per_case_method_and_no_case_carryover():
    tasks=assignments([f'C{i}' for i in range(12)],[f'R{i}' for i in range(8)],241015)
    assert len(tasks)==96 and len({t['task_id'] for t in tasks})==96
    pairs=Counter((t['source_case_id'],t['condition']) for t in tasks)
    assert len(pairs)==48 and set(pairs.values())=={2}
    for reviewer in {t['reviewer_id'] for t in tasks}:
        own=[t for t in tasks if t['reviewer_id']==reviewer]
        assert len({t['source_case_id'] for t in own})==12
        assert set(Counter(t['condition'] for t in own).values())=={3}
    assert tasks==assignments([f'C{i}' for i in range(12)],[f'R{i}' for i in range(8)],241015)


def test_hand_computed_metrics_and_constant_paired_differences():
    key,ratings=key_and_ratings();report=score(key,ratings,'synthetic_qa',bootstrap_samples=100)
    assert report['human_ratings']==0 and not report['effectiveness_claim_allowed']
    assert report['by_condition']['pure_news']['precision']['mean']==1
    assert report['by_condition']['filing_diff']['precision']['mean']==.5
    assert report['by_condition']['pure_news']['elapsed_seconds']['median']==60
    comparison=report['pure_news_minus_baseline']['filing_diff']
    for metric,difference in [('precision',.5),('recall',.5),('usefulness',2.),('elapsed_seconds',-60.)]:
        assert comparison[metric]['mean_difference']==difference
        assert comparison[metric]['descriptive_case_bootstrap_95_interval']==[difference,difference]


def test_zero_denominators_do_not_become_perfect_accuracy():
    key,ratings=key_and_ratings()
    for row in ratings:
        row.update(factual_claims='0',supported_claims='0',gold_changes='0',identified_gold_changes='0',abstained='true')
    report=score(key,ratings,'synthetic_qa',bootstrap_samples=100)
    for method in METHODS:
        assert report['by_condition'][method]['precision']['mean'] is None
        assert report['by_condition'][method]['recall']['mean'] is None
        assert report['by_condition'][method]['abstention_accuracy']['mean']==1
    assert report['pure_news_minus_baseline']['filing_diff']['precision']['paired_cases']==0


@pytest.mark.parametrize('mutation',['missing','duplicate','wrong_reviewer','fake_human','self_adjudication','denominator','nonfinite_time','missing_gold','inconsistent_gold'])
def test_invalid_or_incomplete_ratings_cannot_produce_a_usefulness_claim(mutation):
    key,ratings=key_and_ratings()
    if mutation=='missing':ratings.pop()
    elif mutation=='duplicate':ratings[-1]=ratings[0].copy()
    elif mutation=='wrong_reviewer':ratings[0]['reviewer_id']='OTHER'
    elif mutation=='fake_human':ratings[0]['reviewer_kind']='human'
    elif mutation=='self_adjudication':ratings[0]['adjudicator_id']=ratings[0]['reviewer_id']
    elif mutation=='denominator':ratings[0]['supported_claims']='3'
    elif mutation=='nonfinite_time':ratings[0]['elapsed_seconds']='nan'
    elif mutation=='missing_gold':ratings[0]['gold_changes']=''
    elif mutation=='inconsistent_gold':ratings[0]['gold_changes']='3'
    with pytest.raises(ValueError):score(key,ratings,'synthetic_qa',bootstrap_samples=100)


def test_human_mode_never_silently_accepts_software_fixture():
    key,ratings=key_and_ratings()
    with pytest.raises(ValueError,match='human evidence'):score(key,ratings,'human')
    for row in ratings:row['reviewer_kind']='human'
    report=score(key,ratings,'human',bootstrap_samples=100)
    assert report['human_ratings']==32 and report['status'].startswith('CALIBRATION ONLY')
    assert not report['effectiveness_claim_allowed']  # a flag is not independent verification of the people


def test_prior_familiarity_invalidates_prospective_analysis_instead_of_dropping_rows():
    key,ratings=key_and_ratings();key['purpose']='prospective';ratings[0]['prior_familiarity']='true'
    with pytest.raises(ValueError,match='Prior familiarity'):score(key,ratings,'synthetic_qa')


def test_actual_calibration_source_hashes_and_brand_blinded_packets(tmp_path):
    root=Path(__file__).resolve().parents[1];cases=calibration_cases(root);folder=tmp_path/'study'
    before={c['source_file']:(root/c['source_file']).read_bytes() for c in cases}
    key=prepare(cases,[f'R{i}' for i in range(8)],folder)
    assert len(key['tasks'])==24 and key['human_results_collected']==0
    for reviewer in key['reviewer_slots']:
        page=(folder/(reviewer+'.html')).read_text(encoding='utf-8')
        payload=page.split('<script type="application/json" id="data">')[1].split('</script>')[0]
        data=json.loads(payload)
        assert len(data['tasks'])==3
        assert all('condition' not in task and 'source_case_id' not in task for task in data['tasks'])
        assert 'PRIVATE_ASSIGNMENT_KEY' not in page
    assert all((root/p).read_bytes()==b for p,b in before.items())
    with pytest.raises(ValueError,match='already exists'):prepare(cases,key['reviewer_slots'],folder)
    with pytest.raises(ValueError,match='unexposed'):prepare(cases,key['reviewer_slots'],tmp_path/'prospective',purpose='prospective')


def test_unsafe_reviewer_names_and_unbalanced_design_are_rejected(tmp_path):
    cases=calibration_cases(Path(__file__).resolve().parents[1])
    with pytest.raises(ValueError,match='filename-safe'):prepare(cases,['../outside']+[f'R{i}' for i in range(7)],tmp_path/'bad')
    with pytest.raises(ValueError,match='multiples of four'):assignments(['A','B'],['R1','R2'],1)


def test_revised_source_or_condition_cannot_reuse_old_ratings(tmp_path):
    """A material packet revision is a different study even with the same seed."""
    cases=calibration_cases(Path(__file__).resolve().parents[1]);slots=[f'R{i}' for i in range(8)]
    original=prepare(cases,slots,tmp_path/'original',seed=17)
    identical=prepare(copy.deepcopy(cases),slots,tmp_path/'identical',seed=17)
    assert original['study_id']==identical['study_id']
    assert original['tasks']==identical['tasks']
    changed=copy.deepcopy(cases)
    changed[0]['conditions']['pure_news']['body']+='\nQA-only changed interpretation'
    revised=prepare(changed,slots,tmp_path/'revised',seed=17)
    assert original['study_id']!=revised['study_id']
    assert not ({t['task_id'] for t in original['tasks']}&{t['task_id'] for t in revised['tasks']})
    old_ratings=[{'task_id':t['task_id']} for t in original['tasks']]
    with pytest.raises(ValueError,match='All assigned tasks'):
        score(revised,old_ratings,'synthetic_qa',bootstrap_samples=100)
    changed_source=copy.deepcopy(cases);changed_source[0]['source_sha256']='0'*64
    other_source=prepare(changed_source,slots,tmp_path/'changed-source',seed=17)
    assert original['frozen_inputs_sha256']!=other_source['frozen_inputs_sha256']


@pytest.mark.parametrize('adjudicator',[' ',None,'R1',' R1 '])
def test_adjudicator_cannot_be_blank_or_another_participant(adjudicator):
    key,ratings=key_and_ratings();ratings[0]['adjudicator_id']=adjudicator
    with pytest.raises(ValueError,match='Separate adjudication'):
        score(key,ratings,'synthetic_qa',bootstrap_samples=100)


def participant_export(key,reviewer):
    return {'study_id':key['study_id'],'purpose':key['purpose'],'reviewer_id':reviewer,
            'adjudication_status':'PENDING','reviews':[
                {'task_id':t['task_id'],'reviewer_id':reviewer,'findings':'QA-only invented response',
                 'uncertainty':'QA only; no human observation','abstained':False,'prior_familiarity':True,
                 'usefulness_1_5':3,'active_seconds':7.5,'external_seconds':2.5,'elapsed_seconds':10}
                for t in key['tasks'] if t['reviewer_id']==reviewer]}


def test_export_intake_preserves_answers_but_never_invents_adjudication_or_humans(tmp_path):
    import csv
    key,_=key_and_ratings();paths=[]
    for reviewer in key['reviewer_slots']:
        path=tmp_path/(reviewer+'.json');path.write_text(json.dumps(participant_export(key,reviewer)),encoding='utf-8');paths.append(path)
    output=tmp_path/'intake';receipt=collect_exports(key,paths,output)
    assert receipt['received_tasks']==32 and receipt['missing_task_ids']==[]
    assert receipt['human_ratings']==0 and not receipt['human_participation_verified'] and not receipt['effectiveness_claim_allowed']
    with (output/'adjudicated_ratings.csv').open(newline='',encoding='utf-8') as f:rows=list(csv.DictReader(f))
    assert all(not r[k] for r in rows for k in ('reviewer_kind','adjudicator_id','factual_claims','supported_claims','gold_changes','identified_gold_changes'))
    assert all(r['prior_familiarity']=='true' and r['elapsed_seconds']=='10' for r in rows)
    assert 'condition' not in (output/'participant_responses.csv').read_text(encoding='utf-8')
    assert len(list((output/'original_exports').glob('*.json')))==8
    with pytest.raises(ValueError):score(key,rows,'human',bootstrap_samples=100)
    with pytest.raises(ValueError,match='already exists'):collect_exports(key,paths,output)


@pytest.mark.parametrize('mutation',['stale_study','wrong_reviewer','unknown_task','duplicate_task','blank_findings','boolean_string','nan_time','inconsistent_time','already_adjudicated'])
def test_export_intake_rejects_unbound_or_unusable_responses(tmp_path,mutation):
    key,_=key_and_ratings();payload=participant_export(key,'R0');response=payload['reviews'][0]
    if mutation=='stale_study':payload['study_id']='previous-packet'
    elif mutation=='wrong_reviewer':response['reviewer_id']='R1'
    elif mutation=='unknown_task':response['task_id']='UNKNOWN'
    elif mutation=='duplicate_task':payload['reviews'].append(response.copy())
    elif mutation=='blank_findings':response['findings']='  '
    elif mutation=='boolean_string':response['prior_familiarity']='false'
    elif mutation=='nan_time':response['active_seconds']=float('nan')
    elif mutation=='inconsistent_time':response['elapsed_seconds']=9
    elif mutation=='already_adjudicated':payload['adjudication_status']='APPROVED'
    path=tmp_path/'export.json';path.write_text(json.dumps(payload),encoding='utf-8')
    with pytest.raises(ValueError):collect_exports(key,[path],tmp_path/'intake')
    assert not (tmp_path/'intake').exists()


def test_partial_export_intake_accounts_for_missing_tasks_and_duplicate_reviewer_files(tmp_path):
    key,_=key_and_ratings();payload=participant_export(key,'R0');payload['reviews'].pop()
    path=tmp_path/'partial.json';path.write_text(json.dumps(payload),encoding='utf-8')
    receipt=collect_exports(key,[path],tmp_path/'partial-intake')
    assert receipt['received_tasks']==3 and len(receipt['missing_task_ids'])==29
    assert len(receipt['missing_reviewer_ids'])==7 and receipt['human_ratings']==0
    with pytest.raises(ValueError,match='duplicate reviewer'):collect_exports(key,[path,path],tmp_path/'duplicate-intake')
