import unittest
from agent_platform.contracts import PlatformError
from agent_platform.policies import default_policy
from agent_platform.request_validation import validate_response


class PolicyResponseBindingTest(unittest.TestCase):
    def test_project_subject_cannot_be_substituted_with_a_member_when_optional_id_is_absent(self):
        value = {'project_id':'project', 'agent_id':'member',
            'project':{'version':0,'policy':default_policy()}, 'member':{'version':0,'policy':None},
            'effective':default_policy(), 'environment':{'execution':'trusted_host','arbitrary_shell':False,
                'network_isolated':False,'task_approval_required':True,'delivery_review_required':True}}
        for surface, method, request in [('gateway','permissions.current',{'project_id':'project'}),
                                         ('ipc','permissions:current',{})]:
            with self.subTest(surface=surface), self.assertRaises(PlatformError) as error:
                validate_response(surface, method, value, request)
            self.assertEqual(error.exception.code, 'PROTOCOL_ERROR')
        validate_response('gateway','permissions.current',value,{'project_id':'project','agent_id':'member'})
        validate_response('ipc','permissions:current',value,{'agentId':'member'})
        validate_response('gateway','permissions.current',{**value,'agent_id':None},{'project_id':'project'})
