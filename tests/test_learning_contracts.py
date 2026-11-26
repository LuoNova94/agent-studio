import unittest
import tempfile
from pathlib import Path

from agent_platform.contracts import PlatformError
from agent_platform.request_validation import validate_request, validate_response


class LearningContractsTest(unittest.TestCase):
    def test_casefold_expansion_is_rejected_before_storing_unreadable_data(self):
        from agent_platform.learning_rules import validate_data
        data = {'title':'title','kind':'success','pattern':'pattern','advice':'advice',
            'scope':{'direction':'backend','paths':['test.py'],'extensions':['.py'],
            'include_terms':['ß'*101],'exclude_terms':[],'version_markers':[]}}
        with tempfile.TemporaryDirectory() as directory, self.assertRaises(PlatformError):
            validate_data(Path(directory),data)

    def test_fixed_mutations_reject_forged_authority_and_approval(self):
        value = {'id':'experience','validationHash':'a'*64,'version':2,'reason':'核对后激活','requestId':'request'}
        validate_request('ipc','learning:activate',value)
        for extra in ({'project_id':'foreign'},{'permission':'write'},{'source_hash':'b'*64},{'status':'active'}):
            with self.subTest(extra=extra), self.assertRaises(PlatformError):
                validate_request('ipc','learning:activate',{**value,**extra})
        for version in (True,0,1.5):
            with self.subTest(version=version), self.assertRaises(PlatformError):
                validate_request('ipc','learning:activate',{**value,'version':version})

    def test_match_response_binds_the_exact_experience_and_task(self):
        value = {'id':'experience','task_id':'task','applies':False,'gaps':['excluded_term']}
        validate_response('ipc','learning:match',value,{'id':'experience','taskId':'task'})
        for changed in ({'id':'other'},{'task_id':'other'}):
            with self.subTest(changed=changed), self.assertRaises(PlatformError):
                validate_response('ipc','learning:match',{**value,**changed},{'id':'experience','taskId':'task'})
