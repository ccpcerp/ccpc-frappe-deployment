"""Hosted synthetic upgrade from the previously accepted Phase 2 application.

No live site, credentials, or company records are allowed. Seed using the
old installed app, then migrate and verify using the exact new application.
"""
import json
import os
from pathlib import Path
import sys

import frappe

OLD = "e7882b2f80e55b8b94bc6edfb13ed0381a335a90"
NEW = "bf7cad04de0d21703fa2d92108604a2a12b02672"
SITE = "ci-upgrade.localhost"
DB = "ci_ccpc_cross_run_upgrade"
TABLES = (
    "Stock Entry", "Stock Entry Detail", "Stock Ledger Entry", "GL Entry", "Bin",
    "Withdrawal Slip", "Withdrawal Slip Item", "Equipment Registry",
    "CCPC Expense Mapping Revision", "CCPC Center Mapping Revision",
    "CCPC Mapping Decision Use",
)


def connect():
    frappe.init(SITE, sites_path=".")
    frappe.connect()
    frappe.set_user("Administrator")
    assert frappe.db.sql("SELECT DATABASE()")[0][0] == DB
    assert frappe.conf.pause_scheduler and frappe.conf.disable_scheduler


def snapshot():
    return {dt: frappe.get_all(dt, fields=["*"], order_by="name") for dt in TABLES}


def normalize(value):
    return json.loads(json.dumps(value, default=str, sort_keys=True))


def seed(state_path):
    from frappe.utils.install import install_basic_docs
    from frappe.permissions import AUTOMATIC_ROLES
    from frappe.desk.page.setup_wizard.setup_wizard import add_all_roles_to
    from frappe.installer import install_app
    assert set(frappe.get_installed_apps()) == {"frappe", "erpnext"}
    assert frappe.db.count("User") == 0
    frappe.flags.in_install = "frappe"
    install_basic_docs()
    frappe.get_doc("User", "Administrator").add_roles(*sorted(AUTOMATIC_ROLES))
    add_all_roles_to("Administrator")
    frappe.flags.in_install = False
    frappe.db.commit()
    install_app("ccpcerp")
    frappe.db.commit()
    frappe.destroy()
    connect()
    assert not frappe.db.table_exists("CCPC Material Return")
    assert not frappe.db.table_exists("CCPC Material Return Reversal")
    assert frappe.db.count("GL Entry") == 0
    assert frappe.db.count("Stock Ledger Entry") == 0
    from ccpcerp.patches.v1_0 import create_department_accounting_dimension as department
    from frappe.modules.patch_handler import run_single
    patch_name='ccpcerp.patches.v1_0.create_department_accounting_dimension'
    targets=sorted(set(department.get_doctypes_with_dimensions()))
    assert department.REQUIRED.issubset(targets)
    print('Department targets: '+str(len(targets)),flush=True)
    print('Department missing before repair: '+str(len(department._missing_fields(targets))),flush=True)
    # Fresh app installation may mark patches as completed without executing them.
    # Exercise the exact native repair directly; do not delete or forge Patch Logs.
    logs=frappe.get_all('Patch Log',fields=['name','patch','skipped'],order_by='name')
    department.execute()
    frappe.db.commit()
    assert department._existing_dimension() is not None
    assert not department._missing_fields(targets)
    assert department._budget_options().count('Department')==1
    before=frappe.get_all('Custom Field',filters={'fieldname':'department'},fields=['name','dt','fieldtype','options','modified'],order_by='name')
    department.execute()
    frappe.db.commit()
    assert before==frappe.get_all('Custom Field',filters={'fieldname':'department'},fields=['name','dt','fieldtype','options','modified'],order_by='name')
    assert logs==frappe.get_all('Patch Log',fields=['name','patch','skipped'],order_by='name')
    assert frappe.db.count('GL Entry')==0 and frappe.db.count('Stock Ledger Entry')==0
    print('CCPC_DEPARTMENT_REPAIR_PASS',flush=True)
    # Fresh install skips the app's after_migrate helper; exercise the exact reviewed helper.
    from ccpcerp.setup import ensure_withdrawal_slip_stock_entry_fields
    expected_fields={
        'Stock Entry': {'withdrawal_slip':('Link','Withdrawal Slip'),'withdrawal_slip_issued_by':('Link','User')},
        'Stock Entry Detail': {'withdrawal_slip_item':('Data',None),'ccpc_equipment_at_issue':('Link','Equipment Registry'),'ccpc_equipment_code_at_issue':('Data',None),'ccpc_item_group_at_issue':('Link','Item Group'),'ccpc_expense_mapping_revision':('Link','CCPC Expense Mapping Revision'),'ccpc_center_mapping_revision':('Link','CCPC Center Mapping Revision'),'ccpc_center_assignment_source':('Select','Company Default\nSigned Department Revision')}
    }
    def missing_withdrawal_fields():
        return [(dt,field) for dt,fields in expected_fields.items() for field in fields if not frappe.get_meta(dt).has_field(field) or not frappe.db.has_column(dt,field)]
    print('CCPC_WITHDRAWAL_SCHEMA_MISSING_BEFORE: '+str(len(missing_withdrawal_fields())),flush=True)
    ensure_withdrawal_slip_stock_entry_fields()
    frappe.db.commit()
    for dt,fields in expected_fields.items():
        frappe.clear_cache(doctype=dt)
        for field,(kind,options) in fields.items():
            df=frappe.get_meta(dt).get_field(field)
            assert df and df.fieldtype==kind and (not options or df.options==options), (dt,field)
            assert df.read_only and df.no_copy,(dt,field)
            assert frappe.db.has_column(dt,field),(dt,field)
            assert frappe.db.count('Custom Field',{'dt':dt,'fieldname':field})==1,(dt,field)
    before_fields=frappe.get_all('Custom Field',filters={'name':['in',[dt+'-'+field for dt,fields in expected_fields.items() for field in fields]]},fields=['name','fieldtype','options','read_only','no_copy'],order_by='name')
    assert len(before_fields)==9
    ensure_withdrawal_slip_stock_entry_fields()
    frappe.db.commit()
    assert not missing_withdrawal_fields()
    assert before_fields==frappe.get_all('Custom Field',filters={'name':['in',[r.name for r in before_fields]]},fields=['name','fieldtype','options','read_only','no_copy'],order_by='name')
    print('CCPC_WITHDRAWAL_SCHEMA_REPAIR_PASS: 9 metadata and physical fields',flush=True)
    # Native synthetic company and department masters; no private plant data.
    from erpnext.setup.setup_wizard.operations.install_fixtures import get_preset_records
    transit=[r for r in get_preset_records('Philippines') if r.get('doctype')=='Warehouse Type' and r.get('name')=='Transit']
    assert len(transit)==1
    if not frappe.db.exists('Warehouse Type','Transit'):
        frappe.get_doc(transit[0]).insert()
    assert frappe.db.exists('Warehouse Type','Transit')
    print('CCPC_NATIVE_TRANSIT_FIXTURE_PASS',flush=True)
    companies=[]
    for label,abbr in [('CI Synthetic Alpha','CIA'),('CI Synthetic Beta','CIB')]:
        company=frappe.get_doc(dict(doctype='Company',company_name=label,abbr=abbr,default_currency='PHP',country='Philippines',create_chart_of_accounts_based_on='Standard Template',chart_of_accounts='Standard')).insert()
        assert company.default_currency=='PHP'
        dep=frappe.get_doc(dict(doctype='Department',department_name='CI Maintenance',company=company.name,is_group=0)).insert()
        companies.append((company.name,dep.name))
    company,dep=companies[0]
    other,other_dep=companies[1]
    def equipment(number,department_name):
        return frappe.get_doc(dict(doctype='Equipment Registry',equipment_number=number,equipment_description='Synthetic pump',company=company,department=department_name,status='Active'))
    valid=equipment('CI-PUMP-001',dep).insert()
    assert frappe.db.get_value('Equipment Registry',valid.name,'department')==dep
    def rejected(number,department_name):
        frappe.db.savepoint('equipment_negative')
        try:
            equipment(number,department_name).insert()
        except frappe.ValidationError:
            frappe.db.rollback(save_point='equipment_negative')
        else:
            raise AssertionError('Invalid equipment accepted')
        assert not frappe.db.exists('Equipment Registry',number)
    rejected('CI-PUMP-WRONG',other_dep)
    frappe.db.set_value('Department',dep,'disabled',1)
    frappe.clear_document_cache('Department',dep)
    rejected('CI-PUMP-DISABLED',dep)
    frappe.db.set_value('Department',dep,'disabled',0)
    frappe.clear_document_cache('Department',dep)
    frappe.db.commit()
    assert frappe.db.count('Equipment Registry')==1
    assert frappe.db.count('GL Entry')==0 and frappe.db.count('Stock Ledger Entry')==0
    print('CCPC_EQUIPMENT_MASTER_PASS',flush=True)
    for preset in get_preset_records('Philippines'):
        if preset.get('doctype')=='Stock Entry Type':
            if not frappe.db.exists('Stock Entry Type',preset['name']):
                frappe.get_doc(preset).insert()
            assert frappe.db.get_value('Stock Entry Type',preset['name'],'purpose')==preset['purpose']
    assert frappe.db.exists('Stock Entry Type','Material Receipt')
    assert frappe.db.exists('Stock Entry Type','Material Issue')
    print('CCPC_NATIVE_STOCK_TYPES_PASS',flush=True)
    from frappe.utils import getdate
    from erpnext.accounts.utils import get_fiscal_year
    today=getdate()
    year='CI-'+str(today.year)
    if not frappe.db.exists('Fiscal Year',year):
        frappe.get_doc(dict(doctype='Fiscal Year',year=year,year_start_date=str(today.year)+'-01-01',year_end_date=str(today.year)+'-12-31',companies=[dict(company=c) for c,d in companies])).insert()
    for c,d in companies:
        assert get_fiscal_year(today,company=c)[0]==year
    frappe.db.commit()
    print('CCPC_FISCAL_YEAR_PASS',flush=True)
    # Use actual stock receipts, not fabricated Bin balances.
    warehouse=frappe.db.get_value('Warehouse',{'company':company,'warehouse_name':'Stores','is_group':0},'name')
    assert warehouse
    for dt,name,fields in [('UOM','Nos',{'uom_name':'Nos','must_be_whole_number':1}),('Item Group','CI Materials',{'item_group_name':'CI Materials','is_group':0})]:
        if not frappe.db.exists(dt,name):
            frappe.get_doc(dict(doctype=dt,**fields)).insert()
    item=frappe.get_doc(dict(doctype='Item',item_code='CI-BEARING-001',item_name='Synthetic bearing',item_group='CI Materials',stock_uom='Nos',is_stock_item=1,valuation_method='Moving Average')).insert()
    receipt=frappe.get_doc(dict(doctype='Stock Entry',stock_entry_type='Material Receipt',purpose='Material Receipt',company=company,items=[dict(item_code=item.name,t_warehouse=warehouse,qty=10,basic_rate=100,allow_zero_valuation_rate=0)]))
    receipt.insert()
    receipt.submit()
    frappe.db.commit()
    assert frappe.db.get_value('Bin',{'item_code':item.name,'warehouse':warehouse},'actual_qty')==10
    assert frappe.db.count('Stock Ledger Entry',{'voucher_no':receipt.name,'is_cancelled':0})==1
    print('CCPC_NATIVE_STOCK_RECEIPT_PASS',flush=True)
    def withdrawal(qty):
        return frappe.get_doc(dict(doctype='Withdrawal Slip',requestor='Synthetic Requestor',company=company,requesting_company=company,department=dep,equipment=valid.name,source_warehouse=warehouse,physical_location='Synthetic plant',purpose='Synthetic maintenance',items=[dict(item_code=item.name,requested_qty=qty)]))
    slip=withdrawal(3).insert()
    assert slip.items[0].available_qty==10
    assert slip.work_for_department==dep
    assert slip.equipment_description=='Synthetic pump'
    frappe.db.savepoint('withdrawal_negative')
    try:
        withdrawal(11).insert()
    except frappe.ValidationError as exc:
        assert 'exceeds the current available stock' in str(exc), str(exc)
        frappe.db.rollback(save_point='withdrawal_negative')
    else:
        raise AssertionError('Overstock withdrawal accepted')
    assert frappe.db.count('Withdrawal Slip')==1
    assert frappe.db.get_value('Bin',{'item_code':item.name,'warehouse':warehouse},'actual_qty')==10
    frappe.db.commit()
    print('CCPC_WITHDRAWAL_REQUEST_PASS',flush=True)
    # A second actual receipt establishes the weighted average before issue.
    receipt2=frappe.get_doc(dict(doctype='Stock Entry',stock_entry_type='Material Receipt',purpose='Material Receipt',company=company,items=[dict(item_code=item.name,t_warehouse=warehouse,qty=10,basic_rate=150,allow_zero_valuation_rate=0)]))
    receipt2.insert()
    receipt2.submit()
    frappe.db.commit()
    from frappe.utils import flt
    balance=frappe.db.get_value('Bin',{'item_code':item.name,'warehouse':warehouse},['actual_qty','valuation_rate','stock_value'],as_dict=True)
    assert flt(balance.actual_qty,6)==20
    assert flt(balance.valuation_rate,6)==125
    assert flt(balance.stock_value,2)==2500
    assert frappe.db.get_value('Item',item.name,'valuation_method')=='Moving Average'
    for voucher,expected in [(receipt.name,1000),(receipt2.name,1500)]:
        entries=frappe.get_all('GL Entry',filters={'voucher_type':'Stock Entry','voucher_no':voucher,'is_cancelled':0},fields=['debit','credit','company'])
        assert entries and all(e.company==company for e in entries)
        assert flt(sum(e.debit for e in entries),2)==expected
        assert flt(sum(e.credit for e in entries),2)==expected
    print('CCPC_PHP_WEIGHTED_RECEIPTS_PASS: quantity=20 rate=125 value=2500 balanced GL',flush=True)
    # Named, synthetic actors: no real employee data and no welcome email.
    from ccpcerp.setup import ensure_withdrawal_slip_workflow, ensure_withdrawal_slip_requestor_permissions, ensure_stockroom_personnel_permissions
    ensure_withdrawal_slip_requestor_permissions()
    ensure_stockroom_personnel_permissions()
    ensure_withdrawal_slip_workflow()
    frappe.db.commit()
    from frappe.model.workflow import apply_workflow, get_workflow
    assert get_workflow('Withdrawal Slip').workflow_state_field=='status'
    print('CCPC_WITHDRAWAL_WORKFLOW_READY',flush=True)
    from ccpcerp.ccpc_erp.withdrawal_slip_stock import issue_withdrawal_slip, _assert_independent_issuer
    for email,role in [('ci-preparer@example.invalid','Stockroom Personnel'),('ci-issuer@example.invalid','Stockroom Personnel'),('ci-outsider@example.invalid','Maintenance Supervisor')]:
        assert frappe.db.exists('Role',role)
        user=frappe.get_doc(dict(doctype='User',email=email,first_name=email.split('@')[0],enabled=1,user_type='System User',send_welcome_email=0,roles=[dict(role=r) for r in ([role,'Withdrawal Slip Requestor'] if email=='ci-preparer@example.invalid' else [role])]))
        user.insert()
        assert role in frappe.get_roles(email)
    frappe.db.commit()
    # Real workflow transitions on a new slip owned by a named requestor.
    from ccpcerp.ccpc_erp.bc_mapping_policy import MappingPolicyError
    frappe.set_user('ci-preparer@example.invalid')
    try:
        linked=withdrawal(3).insert()
        assert linked.owner==linked.approving_supervisor=='ci-preparer@example.invalid'
        linked=apply_workflow(linked.as_dict(),'Approve & Send to Stockroom')
        assert linked.status=='Approved'
        frappe.db.commit()
        frappe.set_user('ci-issuer@example.invalid')
        linked=apply_workflow(linked.as_dict(),'Start Review')
        assert linked.status=='Stockroom Review'
        linked.received_by='Synthetic receiver'
        linked.save()
        frappe.db.commit()
        print('CCPC_REAL_WITHDRAWAL_REVIEW_PASS',flush=True)
        assert not frappe.db.count('CCPC Expense Mapping Scope',{'company':company,'item_group':item.item_group})
        try:
            issue_withdrawal_slip(linked.name)
        except MappingPolicyError as exc:
            assert 'Expected exactly one locked CCPC Expense Mapping Scope' in str(exc),str(exc)
            frappe.db.rollback()
        else:
            raise AssertionError('Issue accepted without signed expense mapping')
    finally:
        frappe.set_user('Administrator')
        frappe.db.rollback()
    assert frappe.db.count('Stock Entry',{'withdrawal_slip':linked.name})==0
    assert frappe.db.get_value('Withdrawal Slip',linked.name,'status')=='Stockroom Review'
    assert frappe.db.get_value('Bin',{'item_code':item.name,'warehouse':warehouse},'actual_qty')==20
    assert flt(frappe.db.get_value('Bin',{'item_code':item.name,'warehouse':warehouse},'stock_value'),2)==2500
    print('CCPC_UNSIGNED_MAPPING_ISSUE_REJECTED_PASS',flush=True)
    # Synthetic Finance actors with explicit Company-scoped permission, not Stockroom.
    from ccpcerp.ccpc_erp.bc_mapping_workflow import propose_mapping, get_mapping_review, approve_mapping
    from ccpcerp.ccpc_erp.bc_finance_evidence import sign_mapping_decision
    maker='ci-finance-maker@example.invalid'
    checker='ci-finance-checker@example.invalid'
    for email,role in [(maker,'CCPC Mapping Preparer'),(checker,'CCPC Accounting Mapping Approver')]:
        user=frappe.get_doc(dict(doctype='User',email=email,first_name=email.split('@')[0],enabled=1,user_type='System User',send_welcome_email=0,roles=[dict(role=role)]))
        user.insert()
        frappe.get_doc(dict(doctype='User Permission',user=email,allow='Company',for_value=company,apply_to_all_doctypes=1)).insert()
        assert role in frappe.get_roles(email) and 'Stockroom Personnel' not in frappe.get_roles(email)
    account=frappe.db.get_value('Company',company,'stock_adjustment_account')
    center=frappe.db.get_value('Company',company,'cost_center')
    assert account and center
    assert frappe.db.get_value('Account',account,'root_type')=='Expense'
    frappe.db.commit()
    approved={}
    for kind,source,value in [('Expense',item.item_group,account),('Center',dep,center)]:
        frappe.set_user(maker)
        try:
            proposal=propose_mapping(kind,company,source,value)
            assert proposal['state']=='Draft'
            frappe.db.commit()
            frappe.set_user(checker)
            review=get_mapping_review(kind,proposal['name'])
            assert review['owner']==maker and review['value']==value and review['company']==company and review['state']=='Draft'
            signed=sign_mapping_decision(kind,proposal['name'],review['modified'],'Approve')
            assert signed['state']=='Signed'
            frappe.db.commit()
            rev_dt='CCPC '+kind+' Mapping Revision'
            assert frappe.db.get_value(rev_dt,proposal['name'],'approval_state')=='Draft'
            assert not frappe.db.exists('CCPC Mapping Decision Use',{'decision':signed['name']})
            result=approve_mapping(kind,proposal['name'],review['modified'],signed['name'])
            assert result['state']=='Approved' and result['approved_by']==checker
            frappe.db.commit()
            assert frappe.db.count('CCPC Mapping Decision Use',{'decision':signed['name']})==1
            assert frappe.db.get_value(rev_dt,proposal['name'],'approval_reference')==signed['name']
            approved[kind]=proposal['name']
            print('CCPC_SIGNED_'+kind.upper()+'_MAPPING_PASS',flush=True)
        finally:
            frappe.set_user('Administrator')
            frappe.db.rollback()
    assert len(approved)==2
    assert frappe.db.count('Stock Entry',{'withdrawal_slip':linked.name})==0
    assert frappe.db.get_value('Bin',{'item_code':item.name,'warehouse':warehouse},'actual_qty')==20
    print('CCPC_SIGNED_FINANCE_MAPPINGS_PASS',flush=True)
    # Real linked issue through original endpoint, not a manually linked native voucher.
    issuer='ci-issuer@example.invalid'
    frappe.set_user(issuer)
    try:
        result=issue_withdrawal_slip(linked.name)
        assert result['submitted']==1
        issue_name=result['name']
        frappe.db.commit()
    finally:
        frappe.set_user('Administrator')
        frappe.db.rollback()
    posted=frappe.get_doc('Stock Entry',issue_name)
    assert posted.docstatus==1 and posted.company==company and posted.withdrawal_slip==linked.name
    print('CCPC_LINKED_POSTED_HEADER: '+str(dict(department=posted.department,expected_department=dep,issuer=posted.withdrawal_slip_issued_by,expected_issuer=issuer)),flush=True)
    assert posted.department==dep,(posted.department,dep)
    assert posted.withdrawal_slip_issued_by==issuer,(posted.withdrawal_slip_issued_by,issuer)
    assert len(posted.items)==1
    row=posted.items[0]
    assert row.withdrawal_slip_item==linked.items[0].name
    assert row.department==dep and row.expense_account==account and row.cost_center==center
    assert row.ccpc_equipment_at_issue==valid.name and row.ccpc_equipment_code_at_issue==valid.name
    assert row.ccpc_item_group_at_issue==item.item_group
    assert row.ccpc_expense_mapping_revision==approved['Expense']
    assert row.ccpc_center_mapping_revision==approved['Center']
    assert row.ccpc_center_assignment_source=='Signed Department Revision'
    assert flt(row.transfer_qty,6)==3
    balance=frappe.db.get_value('Bin',{'item_code':item.name,'warehouse':warehouse},['actual_qty','valuation_rate','stock_value'],as_dict=True)
    assert flt(balance.actual_qty,6)==17 and flt(balance.valuation_rate,6)==125 and flt(balance.stock_value,2)==2125,dict(balance)
    sle=frappe.get_all('Stock Ledger Entry',filters={'voucher_no':issue_name,'is_cancelled':0},fields=['actual_qty','stock_value_difference'])
    assert len(sle)==1 and flt(sle[0].actual_qty,6)==-3 and flt(sle[0].stock_value_difference,2)==-375
    entries=frappe.get_all('GL Entry',filters={'voucher_type':'Stock Entry','voucher_no':issue_name,'is_cancelled':0},fields=['account','debit','credit','company','department','cost_center'])
    assert entries and all(e.company==company for e in entries)
    assert flt(sum(e.debit for e in entries),2)==375 and flt(sum(e.credit for e in entries),2)==375
    expense=[e for e in entries if e.account==account]
    assert expense and all(e.department==dep and e.cost_center==center for e in expense)
    assert flt(sum(e.debit-e.credit for e in expense),2)==375
    linked.reload()
    assert linked.status=='Fully Issued' and linked.issued_by==issuer
    assert flt(linked.items[0].issued_qty,6)==3 and flt(linked.items[0].net_used_qty,6)==3
    assert frappe.db.count('Stock Entry',{'withdrawal_slip':linked.name,'docstatus':1})==1
    print('CCPC_LINKED_ISSUE_PASS: quantity=17 rate=125 value=2125 expense=375 department and equipment provenance',flush=True)
    frappe.set_user(issuer)
    try:
        try:
            issue_withdrawal_slip(linked.name)
        except frappe.ValidationError as exc:
            assert 'must be in Stockroom Review' in str(exc) or 'already has a submitted' in str(exc),str(exc)
            frappe.db.rollback()
        else:
            raise AssertionError('Duplicate linked issue accepted')
    finally:
        frappe.set_user('Administrator')
        frappe.db.rollback()
    assert frappe.db.count('Stock Entry',{'withdrawal_slip':linked.name})==1
    assert frappe.db.count('Stock Ledger Entry',{'voucher_no':issue_name,'is_cancelled':0})==1
    assert frappe.db.count('GL Entry',{'voucher_type':'Stock Entry','voucher_no':issue_name,'is_cancelled':0})==len(entries)
    assert frappe.db.get_value('Bin',{'item_code':item.name,'warehouse':warehouse},['actual_qty','valuation_rate','stock_value'],as_dict=True)==balance
    print('CCPC_LINKED_ISSUE_RETRY_REJECTED_PASS',flush=True)

    # Grant two independent named actors authority without modifying original
    # transaction provenance. All actors are disposable synthetic users.
    actors = ["ci-upgrade-return@example.invalid", "ci-upgrade-reverse@example.invalid"]
    for actor in actors:
        frappe.get_doc(dict(doctype="User", email=actor, first_name="Synthetic upgrade actor",
            enabled=1, user_type="System User", send_welcome_email=0,
            roles=[dict(role="Stockroom Personnel")])).insert()
        frappe.get_doc(dict(doctype="User Permission", user=actor, allow="Company",
            for_value=company, apply_to_all_doctypes=1)).insert()
    frappe.db.commit()
    data = normalize(dict(records=snapshot(), slip=linked.name, issue=issue_name,
        row=row.name, item=item.name, warehouse=warehouse, company=company,
        department=dep, account=account, center=center, approved=approved, actors=actors))
    fd = os.open(state_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as stream:
        json.dump(data, stream, sort_keys=True)
    print("CCPC_OLD_VERSION_ISSUE_PASS: actual three-unit issue, PHP375, before-upgrade evidence captured", flush=True)


def upgrade(state_path):
    from frappe.migrate import SiteMigration
    from frappe.utils import flt
    state = json.loads(state_path.read_text())
    assert not frappe.db.table_exists("CCPC Material Return")
    assert state["records"] == normalize(snapshot())
    frappe.db.rollback()
    SiteMigration(skip_failing=False, skip_search_index=True, skip_fixtures=False).run(None)
    connect()
    after = normalize(snapshot())
    for dt, rows in state["records"].items():
        assert rows == after[dt], "Upgrade altered existing records: " + dt
    for dt, fields in (("CCPC Material Return", ("request_id", "receipt")),
                       ("CCPC Material Return Reversal", ("request_id", "material_return", "compensation"))):
        assert frappe.db.table_exists(dt) and frappe.db.count(dt) == 0
        assert not frappe.get_meta(dt).permissions
        indexes = frappe.db.sql("SHOW INDEX FROM " + chr(96) + "tab" + dt + chr(96), as_dict=True)
        for field in fields:
            assert any(r.Column_name == field and int(r.Non_unique) == 0 and int(r.Seq_in_index) == 1 for r in indexes)
    print("CCPC_EXISTING_SITE_UPGRADE_PRESERVATION_PASS: 11 complete datasets and new unique indexes", flush=True)
    frappe.db.rollback()
    from ccpcerp.ccpc_erp.linked_return_api import get_return_context, submit_return, submit_reversal
    actor, peer = state["actors"]
    frappe.set_user(actor)
    ctx = get_return_context(state["slip"])
    assert ctx["issued_qty"] == 3 and ctx["returned_qty"] == 0 and ctx["remaining_qty"] == 3 and ctx["unit_cost_cents"] == 12500
    result = submit_return(state["slip"], 1, "ci-upgrade-return-001")
    assert result == {"name": "ci-upgrade-return-001", "submitted": 1}
    frappe.db.commit()
    frappe.set_user("Administrator")
    receipt = frappe.get_doc("CCPC Material Return", result["name"])
    assert receipt.original_issue == state["issue"] and receipt.returned_cost_cents == 12500
    assert receipt.expense_revision == state["approved"]["Expense"] and receipt.center_revision == state["approved"]["Center"]
    def check_balance(qty, value, returned):
        row = frappe.db.get_value("Bin", {"item_code": state["item"], "warehouse": state["warehouse"]},
            ["actual_qty", "valuation_rate", "stock_value"], as_dict=True)
        assert (flt(row.actual_qty,6), flt(row.valuation_rate,6), flt(row.stock_value,2)) == (qty,125,value)
        slip = frappe.get_doc("Withdrawal Slip", state["slip"])
        assert (flt(slip.items[0].issued_qty), flt(slip.items[0].returned_qty), flt(slip.items[0].net_used_qty)) == (3,returned,3-returned)
    check_balance(18,2250,1)
    frappe.db.rollback()
    frappe.set_user(peer)
    rev = submit_reversal(state["slip"], result["name"], "ci-upgrade-reversal-001", "Synthetic upgrade rehearsal")
    assert rev == {"name": "ci-upgrade-reversal-001", "submitted": 1}
    frappe.db.commit()
    frappe.set_user("Administrator")
    reversal = frappe.get_doc("CCPC Material Return Reversal", rev["name"])
    assert reversal.material_return == receipt.name and reversal.reversed_cost_cents == 12500
    for voucher, qty, debit in ((receipt.receipt,1,-125),(reversal.compensation,-1,125)):
        sle = frappe.get_all("Stock Ledger Entry", filters={"voucher_no": voucher,"is_cancelled":0},
            fields=["actual_qty","stock_value_difference"])
        assert len(sle)==1 and flt(sle[0].actual_qty,6)==qty and flt(sle[0].stock_value_difference,2)==qty*125
        gl = frappe.get_all("GL Entry", filters={"voucher_type":"Stock Entry","voucher_no":voucher,"is_cancelled":0},
            fields=["account","debit","credit","company","department","cost_center"])
        assert gl and all(g.company==state["company"] for g in gl)
        assert flt(sum(g.debit for g in gl),2)==125 and flt(sum(g.credit for g in gl),2)==125
        assert flt(sum(g.debit-g.credit for g in gl if g.account==state["account"] and g.department==state["department"] and g.cost_center==state["center"]),2)==debit
    check_balance(17,2125,0)
    for dt in ("Stock Entry","Stock Entry Detail","Stock Ledger Entry","GL Entry","Equipment Registry",
               "CCPC Expense Mapping Revision","CCPC Center Mapping Revision","CCPC Mapping Decision Use"):
        original = state["records"][dt]
        if original:
            now = normalize(frappe.get_all(dt, filters={"name":["in",[row["name"] for row in original]]},
                fields=["*"], order_by="name"))
            assert now == original, "Historical row changed after upgraded return: " + dt
    assert frappe.db.count("CCPC Material Return") == 1
    assert frappe.db.count("CCPC Material Return Reversal") == 1
    frappe.db.rollback()
    print("CCPC_HISTORICAL_ISSUE_RETURN_REVERSAL_PASS: PHP125 each; original records unchanged", flush=True)


def billing_authority(state_path):
    from ccpcerp.ccpc_erp.intercompany_billing_authority import (
        PREPARER_ROLE, CHECKER_ROLE, require_billing_actor,
        require_distinct_billing_review,
    )
    from ccpcerp.ccpc_erp.phase1_release_scope import (
        Phase1ScopeError, require_billing_disabled, require_same_company_issue,
    )
    state = json.loads(state_path.read_text())
    issuing = state["company"]
    requesting = "CI Synthetic Beta"
    assert issuing != requesting
    for company in (issuing, requesting):
        assert frappe.db.get_value("Company", company, "default_currency") == "PHP"
    # Both the accepted historical upgrade and the new-pin compatibility
    # stage have posted and independently reversed a return. Require the
    # exact expected records, rather than weakening the old count assertion.
    expected_returns={"ci-upgrade-return-001":12500,"ci-fractional-regression-return-001":25000}
    expected_reversals={"ci-upgrade-reversal-001":("ci-upgrade-return-001",12500),
                        "ci-fractional-regression-reverse-001":("ci-fractional-regression-return-001",25000)}
    returns=frappe.get_all("CCPC Material Return",fields=["name","original_issue","returned_cost_cents"])
    reversals=frappe.get_all("CCPC Material Return Reversal",fields=["name","material_return","reversed_cost_cents"])
    assert len(returns)==len(reversals)==2
    assert {row.name:row.returned_cost_cents for row in returns}==expected_returns
    assert all(row.original_issue==state["issue"] for row in returns)
    assert {row.name:(row.material_return,row.reversed_cost_cents) for row in reversals}==expected_reversals
    print("CCPC_PHYSICAL_RETURN_HISTORY_CARRY_FORWARD_PASS: two exact returns and matching independent reversals",flush=True)

    # These Role and User Permission records exist solely in the disposable
    # fixture. No release migration, site-wide grants or actual billing yet.
    for role in (PREPARER_ROLE, CHECKER_ROLE):
        if not frappe.db.exists("Role", role):
            frappe.get_doc(dict(doctype="Role", role_name=role, desk_access=1)).insert()
    names = {}
    for key, roles, grants in (
        ("maker", [PREPARER_ROLE], [issuing, requesting]),
        ("checker", [CHECKER_ROLE], [issuing, requesting]),
        ("both", [PREPARER_ROLE, CHECKER_ROLE], [issuing, requesting]),
        ("only_issuer", [PREPARER_ROLE], [issuing]),
        ("only_requester", [CHECKER_ROLE], [requesting]),
        ("stockroom", [PREPARER_ROLE, "Stockroom Personnel"], [issuing, requesting]),
        ("system_manager", ["System Manager"], [issuing, requesting]),
        ("disabled", [PREPARER_ROLE], [issuing, requesting]),
        ("scoped", [PREPARER_ROLE], [issuing]),
    ):
        actor = "ci-billing-" + key + "@example.invalid"
        names[key] = actor
        frappe.get_doc(dict(doctype="User", email=actor, first_name="Synthetic billing " + key,
            enabled=1, user_type="System User", send_welcome_email=0,
            roles=[dict(role=role) for role in roles])).insert()
        for company in grants:
            frappe.get_doc(dict(doctype="User Permission", user=actor, allow="Company",
                for_value=company, apply_to_all_doctypes=1)).insert()
    frappe.get_doc(dict(doctype="User Permission", user=names["scoped"], allow="Company",
        for_value=requesting, apply_to_all_doctypes=0,
        applicable_for="Intercompany Material Billing Batch")).insert()
    frappe.db.set_value("User", names["disabled"], "enabled", 0)
    frappe.db.commit()

    def protected():
        result = snapshot()
        for dt in ("CCPC Material Return", "CCPC Material Return Reversal",
                   "Intercompany Material Billing Batch", "Sales Invoice", "Purchase Invoice"):
            result[dt] = frappe.get_all(dt, fields=["*"], order_by="name")
        return normalize(result)
    before = protected()
    frappe.db.rollback()
    passed = rejected = 0

    def allowed(actor, role):
        nonlocal passed
        frappe.set_user(actor)
        try:
            assert require_billing_actor(role, issuing, requesting) == actor
            passed += 1
        finally:
            frappe.db.rollback()
            frappe.set_user("Administrator")
            frappe.db.rollback()

    def denied(actor, role, reason):
        nonlocal rejected
        frappe.set_user(actor)
        try:
            try:
                require_billing_actor(role, issuing, requesting)
            except frappe.PermissionError as exc:
                assert reason in str(exc), (reason, str(exc))
                rejected += 1
            else:
                raise AssertionError("Unauthorized billing actor accepted")
        finally:
            frappe.db.rollback()
            frappe.set_user("Administrator")
            frappe.db.rollback()

    allowed(names["maker"], PREPARER_ROLE)
    allowed(names["checker"], CHECKER_ROLE)
    denied("Administrator", PREPARER_ROLE, "named billing actor")
    denied("Guest", PREPARER_ROLE, "named billing actor")
    denied(names["maker"], CHECKER_ROLE, "required explicit role")
    denied(names["checker"], PREPARER_ROLE, "required explicit role")
    denied(names["only_issuer"], PREPARER_ROLE, "required Company")
    denied(names["only_requester"], CHECKER_ROLE, "required Company")
    denied(names["stockroom"], PREPARER_ROLE, "Stockroom Personnel")
    denied(names["system_manager"], CHECKER_ROLE, "required explicit role")
    denied(names["disabled"], PREPARER_ROLE, "not an enabled User")
    denied(names["scoped"], PREPARER_ROLE, "required Company")
    denied(names["maker"], "System Manager", "Unknown billing authority role")

    allowed(names["both"], PREPARER_ROLE)
    allowed(names["both"], CHECKER_ROLE)
    assert require_distinct_billing_review(names["maker"], names["checker"]) == (names["maker"], names["checker"])
    passed += 1
    for maker, checker in ((names["both"], names["both"]), (names["maker"], names["maker"].upper()),
                           ("Administrator", names["checker"]), (names["maker"], "Guest")):
        try:
            require_distinct_billing_review(maker, checker)
        except frappe.PermissionError as exc:
            assert "two different named users" in str(exc)
            rejected += 1
        else:
            raise AssertionError("Invalid independent billing review accepted")
    frappe.db.rollback()

    # Verify that revoked authorization is rejected on a fresh locked read,
    # without changing the release gate or any stock/accounting documents.
    grant = frappe.db.get_value("User Permission",
        {"user":names["maker"],"allow":"Company","for_value":requesting}, "name")
    assert grant
    frappe.delete_doc("User Permission", grant)
    frappe.db.commit()
    denied(names["maker"], PREPARER_ROLE, "required Company")
    assert protected() == before
    frappe.db.rollback()
    for operation in (require_billing_disabled, lambda: require_same_company_issue(issuing, requesting)):
        try:
            operation()
        except Phase1ScopeError:
            rejected += 1
        else:
            raise AssertionError("Existing release guard was weakened")
    assert passed == 5 and rejected == 18, (passed, rejected)
    print("CCPC_INTERCOMPANY_AUTHORITY_PASS: 5 positive and 18 negative checks; financial records unchanged; release gates disabled", flush=True)


def cross_company_issue(state_path):
    from frappe.model.workflow import apply_workflow
    from frappe.utils import flt
    from ccpcerp.ccpc_erp.intercompany_issue_scope import require_issue_scope
    from ccpcerp.ccpc_erp.withdrawal_slip_stock import issue_withdrawal_slip
    from ccpcerp.ccpc_erp.phase1_release_scope import require_billing_disabled, Phase1ScopeError
    state = json.loads(state_path.read_text())
    issuing, requesting = state["company"], "CI Synthetic Beta"
    issuer, preparer = "ci-issuer@example.invalid", "ci-preparer@example.invalid"
    departments = frappe.get_all("Department", filters={"company":requesting,"is_group":0,"disabled":0}, pluck="name")
    assert departments
    buyer_department = sorted(departments)[0]
    key = "ccpc_intercompany_issue_review_pairs"
    assert not frappe.conf.get(key), "Unexpected existing review scope"
    # Native targeted schema synchronization, not a claim of full upgrade
    # acceptance with pre-existing legacy billing data.
    for dt in ("intercompany_material_billing_item","intercompany_material_billing_batch"):
        frappe.reload_doc("ccpc_erp","doctype",dt,force=True)
    frappe.db.commit()
    frappe.clear_cache()
    for actor in (issuer, preparer):
        for company in (issuing, requesting):
            filters = {"user":actor,"allow":"Company","for_value":company,"apply_to_all_doctypes":1}
            if not frappe.db.exists("User Permission", filters):
                frappe.get_doc(dict(doctype="User Permission", **filters)).insert()
    frappe.db.commit()
    frappe.set_user(preparer)
    try:
        slip = frappe.get_doc(dict(doctype="Withdrawal Slip",requestor="Synthetic cross-company requester",
            company=issuing,requesting_company=requesting,department=buyer_department,
            work_for_department=state["department"],source_warehouse=state["warehouse"],
            physical_location="Synthetic plant",purpose="Synthetic cross-company maintenance",
            items=[dict(item_code=state["item"],requested_qty=2)])).insert()
        assert not slip.equipment and not slip.job_order
        slip = apply_workflow(slip.as_dict(),"Approve & Send to Stockroom")
        assert slip.status=="Approved"
        frappe.db.commit()
        frappe.set_user(issuer)
        slip=apply_workflow(slip.as_dict(),"Start Review")
        assert slip.status=="Stockroom Review"
        slip.received_by="Synthetic cross-company receiver"
        slip.save()
        frappe.db.commit()
    finally:
        frappe.db.rollback()
        frappe.set_user("Administrator")
        frappe.db.rollback()

    def financial_snapshot():
        records=snapshot()
        for dt in ("CCPC Material Return","CCPC Material Return Reversal",
                   "Intercompany Material Billing Batch","Sales Invoice","Purchase Invoice"):
            records[dt]=frappe.get_all(dt,fields=["*"],order_by="name")
        return normalize(records)

    before=financial_snapshot()
    frappe.db.rollback()
    def denied(operation, reason):
        frappe.set_user(issuer)
        try:
            try:
                operation()
            except frappe.PermissionError as exc:
                assert reason in str(exc),(reason,str(exc))
            else:
                raise AssertionError("Unauthorized cross-company issue accepted")
        finally:
            frappe.db.rollback()
            frappe.set_user("Administrator")
            frappe.db.rollback()

    # Actual endpoint must remain disabled unless the exact direction is opted in.
    denied(lambda:issue_withdrawal_slip(slip.name),"disabled for this Company pair")
    frappe.conf[key]=[[requesting,issuing]]
    denied(lambda:issue_withdrawal_slip(slip.name),"disabled for this Company pair")
    frappe.conf[key]=[[issuing,requesting]]
    grant=frappe.db.get_value("User Permission",{"user":issuer,"allow":"Company","for_value":requesting},"name")
    assert grant
    frappe.delete_doc("User Permission",grant)
    frappe.db.commit()
    denied(lambda:require_issue_scope(frappe.get_doc("Withdrawal Slip",slip.name)),"both Companies required")
    frappe.get_doc(dict(doctype="User Permission",user=issuer,allow="Company",
        for_value=requesting,apply_to_all_doctypes=1)).insert()
    frappe.db.commit()
    assert financial_snapshot()==before
    frappe.db.rollback()

    # The opt-in is only an in-process disposable fixture value; no site
    # config file or production flags are changed. No billing code enabled.
    frappe.set_user(issuer)
    try:
        result=issue_withdrawal_slip(slip.name)
        assert result["submitted"]==1
        frappe.db.commit()
    finally:
        frappe.db.rollback()
        frappe.set_user("Administrator")
        frappe.db.rollback()
        frappe.conf.pop(key,None)
    voucher=frappe.get_doc("Stock Entry",result["name"])
    assert voucher.docstatus==1 and voucher.company==issuing and voucher.withdrawal_slip==slip.name
    assert voucher.department==state["department"] and voucher.withdrawal_slip_issued_by==issuer
    assert len(voucher.items)==1
    row=voucher.items[0]
    assert row.withdrawal_slip_item==slip.items[0].name and row.department==state["department"]
    assert row.expense_account==state["account"] and row.cost_center==state["center"]
    assert row.ccpc_expense_mapping_revision==state["approved"]["Expense"]
    assert row.ccpc_center_mapping_revision==state["approved"]["Center"]
    assert flt(row.transfer_qty,6)==2
    sle=frappe.get_all("Stock Ledger Entry",filters={"voucher_no":voucher.name,"is_cancelled":0},
        fields=["company","warehouse","item_code","actual_qty","stock_value_difference"])
    assert len(sle)==1 and sle[0].company==issuing and sle[0].warehouse==state["warehouse"]
    assert sle[0].item_code==state["item"] and flt(sle[0].actual_qty,6)==-2 and flt(sle[0].stock_value_difference,2)==-250
    gl=frappe.get_all("GL Entry",filters={"voucher_type":"Stock Entry","voucher_no":voucher.name,"is_cancelled":0},
        fields=["account","company","debit","credit","department","cost_center"])
    assert gl and all(g.company==issuing for g in gl)
    assert flt(sum(g.debit for g in gl),2)==250 and flt(sum(g.credit for g in gl),2)==250
    expense=[g for g in gl if g.account==state["account"]]
    assert expense and all(g.department==state["department"] and g.cost_center==state["center"] for g in expense)
    assert flt(sum(g.debit-g.credit for g in expense),2)==250
    balance=frappe.db.get_value("Bin",{"item_code":state["item"],"warehouse":state["warehouse"]},
        ["actual_qty","valuation_rate","stock_value"],as_dict=True)
    assert (flt(balance.actual_qty,6),flt(balance.valuation_rate,6),flt(balance.stock_value,2))==(15,125,1875)
    slip.reload()
    assert slip.status=="Fully Issued" and slip.requesting_company==requesting and slip.department==buyer_department
    assert (flt(slip.items[0].issued_qty),flt(slip.items[0].returned_qty),flt(slip.items[0].net_used_qty))==(2,0,2)
    assert frappe.db.count("Stock Entry",{"withdrawal_slip":slip.name})==1
    for dt in ("Intercompany Material Billing Batch","Sales Invoice","Purchase Invoice","CCPC Material Return","CCPC Material Return Reversal",
               "CCPC Expense Mapping Revision","CCPC Center Mapping Revision","CCPC Mapping Decision Use"):
        assert normalize(frappe.get_all(dt,fields=["*"],order_by="name"))==before[dt],dt
    for dt in ("GL Entry","Stock Ledger Entry"):
        original=[row for row in before[dt] if row["company"]==requesting]
        assert normalize(frappe.get_all(dt,filters={"company":requesting},fields=["*"],order_by="name"))==original
    after=financial_snapshot()
    frappe.db.rollback()
    frappe.conf[key]=[[issuing,requesting]]
    frappe.set_user(issuer)
    try:
        try:
            issue_withdrawal_slip(slip.name)
        except frappe.ValidationError as exc:
            assert "must be in Stockroom Review" in str(exc) or "already has a submitted" in str(exc),str(exc)
        else:
            raise AssertionError("Duplicate cross-company issue accepted")
    finally:
        frappe.db.rollback()
        frappe.set_user("Administrator")
        frappe.db.rollback()
        frappe.conf.pop(key,None)
    assert financial_snapshot()==after
    try:
        require_billing_disabled()
    except Phase1ScopeError:
        pass
    else:
        raise AssertionError("Billing release gate weakened")
    frappe.db.rollback()
    print("CCPC_CROSS_COMPANY_ISSUE_PASS: issuer SLE/GL PHP250; requesting Company unchanged; stock15/125/1875; default scope and replay denied",flush=True)


def billing_source(state_path):
    from datetime import timedelta
    from frappe.utils import getdate
    from ccpcerp.ccpc_erp.intercompany_billing_source import read_billing_source
    from ccpcerp.ccpc_erp.linked_return_source import read_original_issue
    from ccpcerp.ccpc_erp.linked_return_policy import ReturnPolicyError
    from ccpcerp.ccpc_erp.phase1_release_scope import require_billing_disabled, Phase1ScopeError
    state=json.loads(state_path.read_text())
    issuing,requesting=state["company"],"CI Synthetic Beta"
    maker="ci-billing-maker@example.invalid"
    checker="ci-billing-checker@example.invalid"
    # Previous authority rehearsal intentionally revoked the maker grant.
    assert not frappe.db.exists("User Permission",{"user":maker,"allow":"Company","for_value":requesting})
    frappe.get_doc(dict(doctype="User Permission",user=maker,allow="Company",
        for_value=requesting,apply_to_all_doctypes=1)).insert()
    frappe.db.commit()
    slips=frappe.get_all("Withdrawal Slip",filters={"company":issuing,"requesting_company":requesting,"status":"Fully Issued"},pluck="name")
    assert len(slips)==1
    slip=frappe.get_doc("Withdrawal Slip",slips[0])
    vouchers=frappe.get_all("Stock Entry",filters={"withdrawal_slip":slip.name,"docstatus":1},pluck="name")
    assert len(vouchers)==1
    voucher=frappe.get_doc("Stock Entry",vouchers[0])
    assert len(voucher.items)==1
    row=voucher.items[0]
    day=getdate(voucher.posting_date)
    args=(slip.name,voucher.name,row.name,issuing,requesting,day,day)
    def protected():
        data=snapshot()
        for dt in ("CCPC Material Return","CCPC Material Return Reversal",
                   "Intercompany Material Billing Batch","Intercompany Material Billing Item",
                   "Sales Invoice","Purchase Invoice"):
            data[dt]=frappe.get_all(dt,fields=["*"],order_by="name")
        return normalize(data)
    before=protected()
    frappe.db.rollback()
    frappe.set_user(maker)
    try:
        source=read_billing_source(*args)
        assert (source.quantity,source.unit_cost_cents,source.cost_cents)==(2,12500,25000)
        assert source.requesting_department==slip.department and source.issuing_department==state["department"]
        assert source.item==state["item"] and source.posting_date==str(day)
        assert source.expense_revision==state["approved"]["Expense"] and source.center_revision==state["approved"]["Center"]
        assert read_billing_source(*args)==source
    finally:
        frappe.db.rollback()
        frappe.set_user("Administrator")
        frappe.db.rollback()
    assert protected()==before
    frappe.db.rollback()
    rejected=0
    def denied(operation,reason,actor=maker,mutate=None,kind=ReturnPolicyError):
        nonlocal rejected
        try:
            if mutate:
                mutate()
            frappe.set_user(actor)
            try:
                operation()
            except kind as exc:
                assert reason in str(exc),(reason,str(exc))
                rejected+=1
            else:
                raise AssertionError("Invalid billing source accepted: "+reason)
        finally:
            frappe.db.rollback()
            frappe.set_user("Administrator")
            frappe.db.rollback()
        assert protected()==before
        frappe.db.rollback()
    denied(lambda:read_billing_source(*args),"required explicit role",actor=checker,kind=frappe.PermissionError)
    denied(lambda:read_billing_source(*args),"named billing actor",actor="Administrator",kind=frappe.PermissionError)
    denied(lambda:read_billing_source(*args[:3],requesting,issuing,day,day),"Original cross-company issued slip required")
    denied(lambda:read_billing_source(*args[:5],day+timedelta(days=1),day+timedelta(days=1)),"outside billing period")
    denied(lambda:read_original_issue(*args[:3]),"Original same-company issued slip required")
    denied(lambda:read_billing_source(state["slip"],state["issue"],state["row"],issuing,requesting,day,day),"Original cross-company issued slip required")
    denied(lambda:read_billing_source(*args),"detail rates or amounts differ",
        mutate=lambda:frappe.db.set_value("Stock Entry Detail",row.name,"basic_amount",249,update_modified=False))
    sle=frappe.db.get_value("Stock Ledger Entry",{"voucher_no":voucher.name,"is_cancelled":0},"name")
    gl=frappe.db.get_value("GL Entry",{"voucher_no":voucher.name,"account":state["account"],"is_cancelled":0},"name")
    assert sle and gl
    frappe.db.rollback()
    denied(lambda:read_billing_source(*args),"Original GL totals mismatch",
        mutate=lambda:frappe.db.set_value("Stock Ledger Entry",sle,"stock_value_difference",-249,update_modified=False))
    denied(lambda:read_billing_source(*args),"Original GL totals mismatch",
        mutate=lambda:frappe.db.set_value("GL Entry",gl,"debit",249,update_modified=False))
    denied(lambda:read_billing_source(*args),"Original issue tracking mismatch",
        mutate=lambda:frappe.db.set_value("Withdrawal Slip Item",row.withdrawal_slip_item,"issued_qty",1,update_modified=False))
    denied(lambda:read_billing_source(*args),"Billing Department ownership or eligibility mismatch",
        mutate=lambda:frappe.db.set_value("Withdrawal Slip",slip.name,"department",state["department"],update_modified=False))
    def claim():
        # Deliberate orphaned claim in uncommitted disposable test only.
        # Even an orphan or cancelled parent must block reuse until correction policy.
        child=frappe.get_doc(dict(doctype="Intercompany Material Billing Item",name="ci-source-claim",
            parent="ci-orphan-claim",parenttype="Intercompany Material Billing Batch",parentfield="items",
            stock_entry_detail=row.name,stock_entry=voucher.name,withdrawal_slip=slip.name,
            withdrawal_slip_item=row.withdrawal_slip_item,item_code=row.item_code,
            stock_uom=row.stock_uom,posting_date=day,quantity=2,frozen_basic_rate=125,frozen_basic_amount=250))
        child.db_insert()
    denied(lambda:read_billing_source(*args),"already claimed by a billing batch",mutate=claim)
    assert rejected==12
    try:
        require_billing_disabled()
    except Phase1ScopeError:
        pass
    else:
        raise AssertionError("Billing release gate weakened")
    print("CCPC_BILLING_SOURCE_EVIDENCE_PASS: PHP250 original ledger cost, 12 negative checks, no financial or claim writes",flush=True)


def billing_interface_call(scope_issuing,scope_requesting,action,**kwargs):
    """Exercise actual public wrapper without changing the native service tests."""
    from ccpcerp.ccpc_erp import intercompany_billing_api as api
    assert not frappe.conf.get(api.UI_KEY)
    frappe.conf[api.UI_KEY]=[[scope_issuing,scope_requesting]]
    try:
        result=getattr(api,action)(**kwargs)
        print("CCPC_BILLING_API_ACTION_PASS:"+action,flush=True)
        return result
    finally:
        frappe.conf.pop(api.UI_KEY,None)


def billing_interface_context_rehearsal(issuing,requesting,batch):
    from ccpcerp.ccpc_erp import intercompany_billing_api as api
    from frappe.handler import execute_cmd
    from werkzeug.test import EnvironBuilder
    from werkzeug.wrappers import Request
    from frappe.utils import getdate
    assert not frappe.conf.get(api.UI_KEY)
    assert not hasattr(frappe.local,"job")
    prefix="ccpcerp.ccpc_erp.intercompany_billing_api."
    actions=("list_billing_pairs","get_billing_context","prepare_batch","approve_batch","create_invoice_drafts",
             "post_invoices","request_correction","approve_correction","create_correction_drafts","post_correction")
    for action in actions:
        fn=getattr(api,action)
        assert fn in frappe.whitelisted and fn not in frappe.guest_methods
        assert frappe.allowed_http_methods_for_whitelisted_func[fn]==["POST"]
    args=dict(issuing=issuing,requesting=requesting,month=str(getdate(batch.billing_month)),actor_role="checker")
    old_request=getattr(frappe.local,"request",None)
    old_form=getattr(frappe.local,"form_dict",None)
    def call(method,actor,values,action="get_billing_context"):
        frappe.set_user(actor)
        frappe.local.request=Request(EnvironBuilder(method=method).get_environ())
        frappe.local.form_dict=frappe._dict(values)
        return execute_cmd(prefix+action)
    def denied(method,actor,values):
        try:
            call(method,actor,values)
        except frappe.PermissionError:
            pass
        else:
            raise AssertionError("Unauthorized billing context accepted")
        finally:
            frappe.db.rollback()
    try:
        checker="ci-billing-checker@example.invalid"
        maker="ci-billing-maker@example.invalid"
        denied("POST",checker,args)
        frappe.conf[api.UI_KEY]=[[issuing,requesting]]
        denied("GET",checker,args)
        denied("POST","Administrator",args)
        denied("POST",maker,args)
        denied("POST",checker,dict(args,issuing=requesting,requesting=issuing))
        result=call("POST",checker,args)
        assert result["currency"]=="PHP" and result["batch"]["name"]==batch.name
        assert result["batch"]["status"]=="Invoiced" and result["batch"]["total_cents"]==25000
        assert result["batch"]["sales_invoice"]==batch.sales_invoice
        assert result["correction"]["status"]=="Drafted" and result["correction"]["amount_cents"]==25000
        assert "review_approval_digest" not in result["batch"] and "request_digest" not in result["correction"]
        frappe.db.rollback()
        maker_context=call("POST",maker,dict(args,actor_role="preparer"))
        assert maker_context==result
        frappe.db.rollback()
        from ccpcerp.ccpc_erp.linked_return_source import _integer
        line=result["lines"][0]
        source=batch.items[0]
        assert len(result["lines"])==len(batch.items)==1
        for field in ("stock_entry","stock_entry_detail","withdrawal_slip","withdrawal_slip_item",
                      "item_code","item_name","stock_uom","requesting_department","requesting_section",
                      "work_for_department","work_for_section","equipment"):
            assert line[field]==source.get(field),field
        assert line["quantity"]==_integer(source.quantity)
        assert line["unit_cost_cents"]==_integer(source.frozen_basic_rate,100)
        assert line["amount_cents"]==line["valuation_amount_cents"]==25000
        assert line["valuation_rate_cents"]==line["unit_cost_cents"]
        assert line["quantity"]*line["unit_cost_cents"]==line["amount_cents"]
        assert str(line["posting_date"])==str(source.posting_date)
        assert "frozen_basic_rate" not in line and "frozen_basic_amount" not in line
        frappe.set_user("Administrator")
        frappe.db.set_value("Intercompany Material Billing Item",source.name,"frozen_basic_amount",249,update_modified=False)
        try:
            call("POST",checker,args)
        except frappe.ValidationError as exc:
            assert "Frozen billing line arithmetic mismatch" in str(exc)
        else:
            raise AssertionError("Tampered frozen line displayed as valid")
        finally:
            frappe.db.rollback()
        print("CCPC_BILLING_FROZEN_LINES_PASS: exact persisted issue identifiers quantity rate amount and dimensions; tampered amount rejected",flush=True)
        pair_args=dict(actor_role="checker")
        expected=[dict(issuing=issuing,requesting=requesting)]
        frappe.conf[api.UI_KEY]=[[issuing,requesting],[issuing,requesting],[issuing,issuing],
                                [issuing,"CI Unauthorized Missing Company"],None,{"pair":issuing}]
        assert call("POST",checker,pair_args,"list_billing_pairs")==expected
        frappe.db.rollback()
        assert call("POST",maker,dict(actor_role="preparer"),"list_billing_pairs")==expected
        frappe.db.rollback()
        for actor,role in (("ci-billing-only_issuer@example.invalid","preparer"),
                           ("ci-billing-only_requester@example.invalid","checker"),
                           ("ci-billing-scoped@example.invalid","preparer")):
            assert call("POST",actor,dict(actor_role=role),"list_billing_pairs")==[]
            frappe.db.rollback()
        for actor,role,method in (("Administrator","checker","POST"),("ci-billing-stockroom@example.invalid","preparer","POST"),
                                  ("ci-billing-disabled@example.invalid","preparer","POST"),
                                  (maker,"checker","POST"),(checker,"checker","GET")):
            try:
                call(method,actor,dict(actor_role=role),"list_billing_pairs")
            except frappe.PermissionError:
                pass
            else:
                raise AssertionError("Unauthorized pair discovery accepted")
            finally:
                frappe.db.rollback()
        frappe.conf.pop(api.UI_KEY,None)
        assert call("POST",checker,pair_args,"list_billing_pairs")==[]
        frappe.db.rollback()
        print("CCPC_BILLING_PAIR_DISCOVERY_PASS: two authorized roles, three incomplete grants, five denials and default-disabled discovery",flush=True)
        # All write wrappers must be default-disabled even with legitimate actor.
        frappe.conf.pop(api.UI_KEY,None)
        checks=(("prepare_batch",maker,dict(issuing=issuing,requesting=requesting,month=args["month"])),
                ("approve_batch",checker,dict(name=batch.name)),
                ("create_invoice_drafts",checker,dict(name=batch.name)),
                ("post_invoices",checker,dict(name=batch.name)),
                ("request_correction",maker,dict(name=batch.name,request_id="ci-ui-denied-001",reason="Synthetic denied request")),
                ("approve_correction",checker,dict(name=result["correction"]["name"])),
                ("create_correction_drafts",checker,dict(name=result["correction"]["name"],posting_date=args["month"])),
                ("post_correction",checker,dict(name=result["correction"]["name"])))
        for action,actor,values in checks:
            frappe.set_user(actor)
            try:
                getattr(api,action)(**values)
            except frappe.PermissionError as exc:
                assert "interface review is disabled" in str(exc)
            else:
                raise AssertionError("Default-disabled billing action accepted")
            finally:
                frappe.db.rollback()
        print("CCPC_BILLING_API_CONTEXT_PASS: POST-only handler, two authorized roles, five denied contexts and eight default-disabled actions",flush=True)
    finally:
        frappe.db.rollback()
        frappe.set_user("Administrator")
        frappe.conf.pop(api.UI_KEY,None)
        if old_request is None:
            if hasattr(frappe.local,"request"):
                del frappe.local.request
        else:
            frappe.local.request=old_request
        if old_form is None:
            if hasattr(frappe.local,"form_dict"):
                del frappe.local.form_dict
        else:
            frappe.local.form_dict=old_form
        frappe.db.rollback()


def billing_batch(state_path):
    from frappe.utils import getdate, get_first_day, get_last_day, add_months
    from ccpcerp.ccpc_erp.intercompany_batch_prepare import prepare_monthly_batch
    from ccpcerp.ccpc_erp.linked_return_policy import ReturnPolicyError
    from ccpcerp.ccpc_erp.phase1_release_scope import require_billing_disabled, Phase1ScopeError
    state=json.loads(state_path.read_text())
    issuing,requesting=state["company"],"CI Synthetic Beta"
    maker="ci-billing-maker@example.invalid"
    checker="ci-billing-checker@example.invalid"
    key="ccpc_intercompany_batch_review_pairs"
    assert not frappe.conf.get(key)
    batch_dt="Intercompany Material Billing Batch"
    item_dt="Intercompany Material Billing Item"
    assert frappe.db.count(batch_dt)==frappe.db.count(item_dt)==0
    slips=frappe.get_all("Withdrawal Slip",filters={"company":issuing,"requesting_company":requesting,"status":"Fully Issued"},pluck="name")
    assert len(slips)==1
    voucher_name=frappe.db.get_value("Stock Entry",{"withdrawal_slip":slips[0],"docstatus":1},"name")
    voucher=frappe.get_doc("Stock Entry",voucher_name)
    assert len(voucher.items)==1
    day=getdate(voucher.posting_date)
    def protected():
        data=snapshot()
        for dt in ("CCPC Material Return","CCPC Material Return Reversal","Sales Invoice","Purchase Invoice"):
            data[dt]=frappe.get_all(dt,fields=["*"],order_by="name")
        return normalize(data)
    def full():
        return normalize(dict(financial=protected(),batches=frappe.get_all(batch_dt,fields=["*"],order_by="name"),
                              items=frappe.get_all(item_dt,fields=["*"],order_by="name")))
    before=full()
    frappe.db.rollback()
    def denied(operation,actor,kind,reason,baseline):
        frappe.set_user(actor)
        try:
            try:
                operation()
            except kind as exc:
                assert reason in str(exc),(reason,str(exc))
            else:
                raise AssertionError("Invalid billing operation accepted: "+reason)
        finally:
            frappe.db.rollback()
            frappe.set_user("Administrator")
            frappe.db.rollback()
        assert full()==baseline
        frappe.db.rollback()
    denied(lambda:prepare_monthly_batch(issuing,requesting,day),maker,frappe.PermissionError,"disabled for this Company pair",before)
    frappe.conf[key]=[[issuing,requesting]]
    try:
        denied(lambda:prepare_monthly_batch(issuing,requesting,day),checker,frappe.PermissionError,"required explicit role",before)
        denied(lambda:prepare_monthly_batch(requesting,issuing,day),maker,frappe.PermissionError,"disabled for this Company pair",before)
        denied(lambda:prepare_monthly_batch(issuing,requesting,add_months(day,-1)),maker,ReturnPolicyError,"No posted cross-company materials",before)
        def direct_insert():
            frappe.get_doc(dict(doctype=batch_dt,issuing_company=issuing,requesting_company=requesting,
                billing_month=day,status="Draft")).insert(ignore_permissions=True)
        denied(direct_insert,"Administrator",frappe.PermissionError,"billing",before)
        frappe.set_user(maker)
        try:
            name=billing_interface_call(issuing,requesting,"prepare_batch",issuing=issuing,requesting=requesting,month=str(day))["name"]
            # Roll back first attempt to prove the draft and claim are atomic.
            assert frappe.db.count(batch_dt)==frappe.db.count(item_dt)==1
            frappe.db.rollback()
        finally:
            frappe.set_user("Administrator")
            frappe.db.rollback()
        assert full()==before
        frappe.db.rollback()
        # Two distinct named preparers, independent MariaDB connections.
        # The previous rollback rehearsal must leave no persisted draft.
        import subprocess, select, time
        peer="ci-billing-both@example.invalid"
        assert frappe.db.exists("User Permission",{"user":peer,"allow":"Company","for_value":issuing})
        assert frappe.db.exists("User Permission",{"user":peer,"allow":"Company","for_value":requesting})
        race_code="import sys,frappe\nfrom ccpcerp.ccpc_erp.intercompany_batch_prepare import prepare_monthly_batch\nfrom ccpcerp.ccpc_erp.linked_return_policy import ReturnPolicyError\nsite,db,actor,issuing,requesting,day=sys.argv[1:]\nassert site=='ci-upgrade.localhost' and db=='ci_ccpc_cross_run_upgrade'\nfrappe.init(site,sites_path='.')\nfrappe.connect()\ntry:\n    assert frappe.db.sql('SELECT DATABASE()')[0][0]==db\n    assert frappe.conf.pause_scheduler and frappe.conf.disable_scheduler\n    frappe.conf['ccpc_intercompany_batch_review_pairs']=[[issuing,requesting]]\n    frappe.set_user(actor)\n    assert frappe.db.count('Intercompany Material Billing Batch')==0\n    print('CCPC_BATCH_RACE_READY:'+str(frappe.db.sql('SELECT CONNECTION_ID()')[0][0]),flush=True)\n    try:\n        prepare_monthly_batch(issuing,requesting,day)\n    except frappe.QueryDeadlockError as exc:\n        cause=exc.__cause__\n        code=cause.args[0] if cause and cause.args and isinstance(cause.args[0],int) else 0\n        scope_table=next((label for table,label in (\n            ('tabCompany','company'),\n            ('tabIntercompany Material Billing Batch','monthly_batch'),\n        ) if cause and table in str(cause)), 'other')\n        print('CCPC_BATCH_RACE_DB_CONFLICT:'+str(code)+':'+scope_table,flush=True)\n        # Native MariaDB CHECKREAD (1020) can occur on the newly committed\n        # scope row after a stale pre-commit read. A deadlock (1213) also\n        # aborts a transaction. Neither is accepted without rollback,\n        # exact committed counts and a fresh explicit duplicate rejection.\n        assert code==1213 or (code==1020 and scope_table in ('company','monthly_batch')), 'Unexpected database conflict'\n        frappe.db.rollback()\n    except ReturnPolicyError as exc:\n        matches='Monthly billing batch already exists' in str(exc)\n        print('CCPC_BATCH_RACE_POLICY_REJECTION:'+str(matches),flush=True)\n        assert matches\n        frappe.db.rollback()\n    else:\n        frappe.db.rollback()\n        raise AssertionError('Concurrent duplicate monthly batch accepted')\n    counts=(frappe.db.count('Intercompany Material Billing Batch'),frappe.db.count('Intercompany Material Billing Item'))\n    print('CCPC_BATCH_RACE_COMMITTED_COUNTS:'+str(counts),flush=True)\n    assert counts==(1,1)\n    frappe.db.rollback()\n    try:\n        prepare_monthly_batch(issuing,requesting,day)\n    except ReturnPolicyError as exc:\n        assert 'Monthly billing batch already exists' in str(exc)\n        frappe.db.rollback()\n    else:\n        frappe.db.rollback()\n        raise AssertionError('Fresh retry accepted duplicate monthly batch')\n    print('CCPC_BATCH_RACE_LOSER_AND_RETRY_REJECTED',flush=True)\nfinally:\n    frappe.destroy()"
        competitor=None
        frappe.set_user(maker)
        try:
            name=billing_interface_call(issuing,requesting,"prepare_batch",issuing=issuing,requesting=requesting,month=str(day))["name"]
            competitor=subprocess.Popen([sys.executable,"-B","-c",race_code,SITE,DB,peer,issuing,requesting,str(day)],
                stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
            connection=None
            deadline=time.monotonic()+30
            while time.monotonic()<deadline:
                if not select.select([competitor.stdout],[],[],1)[0]:
                    continue
                line=competitor.stdout.readline()
                if line.startswith("CCPC_BATCH_RACE_READY:"):
                    connection=int(line.split(":",1)[1])
                    break
                if not line:
                    break
            assert connection is not None,"Competing preparer did not reach pre-commit read"
            assert connection!=frappe.db.sql("SELECT CONNECTION_ID()")[0][0]
            blocked=False
            deadline=time.monotonic()+20
            while time.monotonic()<deadline:
                for process in frappe.db.sql("SHOW FULL PROCESSLIST",as_dict=True):
                    query=process.get("Info") or ""
                    if int(process.get("Id") or 0)==connection and "tabCompany" in query and "FOR UPDATE" in query.upper():
                        blocked=True
                        break
                if blocked:
                    break
                assert competitor.poll() is None,"Competing preparer exited before lock contention"
                time.sleep(0.1)
            assert blocked,"Actual Company row lock contention not observed"
            print("CCPC_BATCH_RACE_LOCK_OBSERVED",flush=True)
            frappe.db.commit()
            output,errors=competitor.communicate(timeout=45)
            import re
            # Print only explicit bounded markers and safe traceback locations.
            for marker in output.splitlines():
                if re.fullmatch(r"CCPC_BATCH_RACE_(?:DB_CONFLICT:[0-9]+:(?:company|monthly_batch|other)|POLICY_REJECTION:(?:True|False)|COMMITTED_COUNTS:\([0-9]+, [0-9]+\)|LOSER_AND_RETRY_REJECTED)",marker):
                    print(marker,flush=True)
            if competitor.returncode:
                print("CCPC_BATCH_RACE_CHILD_EXIT:"+str(competitor.returncode),flush=True)
                print("CCPC_BATCH_RACE_CHILD_ERROR_CLASSES:"+str(re.findall(r"(?m)^([A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception)):",errors)[-4:]),flush=True)
                print("CCPC_BATCH_RACE_CHILD_FRAMES:"+str(re.findall(r'File "[^"]*?([A-Za-z0-9_.-]+\.py|<string>)", line (\d+), in ([A-Za-z0-9_<>]+)',errors)[-10:]),flush=True)
            assert competitor.returncode==0 and "CCPC_BATCH_RACE_LOSER_AND_RETRY_REJECTED" in output.splitlines(),"Competing preparer or retry failed"
        finally:
            if competitor is not None and competitor.poll() is None:
                competitor.kill()
                competitor.communicate()
            frappe.db.rollback()
            frappe.set_user("Administrator")
            frappe.db.rollback()
        doc=frappe.get_doc(batch_dt,name)
        assert doc.owner==maker and doc.status=="Draft" and doc.docstatus==0
        assert doc.issuing_company==issuing and doc.requesting_company==requesting
        assert getdate(doc.period_start)==get_first_day(day) and getdate(doc.period_end)==get_last_day(day)
        assert len(doc.review_scope_key)==64 and doc.line_count==1 and doc.total_amount==250
        assert not doc.sales_invoice and not doc.purchase_invoice and not doc.approved_by and not doc.finalized_by
        assert len(doc.items)==1 and frappe.db.count(item_dt)==1
        row=doc.items[0]
        assert row.stock_entry==voucher.name and row.stock_entry_detail==voucher.items[0].name
        assert row.quantity==2 and row.frozen_basic_rate==125 and row.frozen_basic_amount==250
        assert protected()==before["financial"]
        after=full()
        frappe.db.rollback()
        denied(lambda:prepare_monthly_batch(issuing,requesting,day),maker,ReturnPolicyError,"Monthly billing batch already exists",after)
        def edit():
            changed=frappe.get_doc(batch_dt,name)
            changed.items[0].frozen_basic_amount=1
            changed.save(ignore_permissions=True)
        denied(edit,"Administrator",frappe.PermissionError,"billing",after)
        denied(lambda:frappe.delete_doc(batch_dt,name,ignore_permissions=True),"Administrator",frappe.PermissionError,"billing",after)
        denied(lambda:frappe.get_doc("Stock Entry",voucher.name).cancel(),"Administrator",frappe.ValidationError,"Billing source claim exists",after)
        # Verify physical uniqueness through an uncommitted direct duplicate
        # insert. The database constraint, not just application checks, must reject it.
        for dt,existing in ((batch_dt,doc),(item_dt,row)):
            clone=frappe.get_doc(existing.as_dict())
            clone.name="ci-duplicate-"+("batch" if dt==batch_dt else "item")
            try:
                clone.db_insert()
            except (frappe.DuplicateEntryError,frappe.UniqueValidationError):
                pass
            else:
                raise AssertionError("Physical duplicate constraint failed: "+dt)
            finally:
                frappe.db.rollback()
            assert full()==after
            frappe.db.rollback()
        try:
            require_billing_disabled()
        except Phase1ScopeError:
            pass
        else:
            raise AssertionError("Billing approval/invoice release gate weakened")
        print("CCPC_MONTHLY_BILLING_CONCURRENCY_PASS: actual Company row lock; one committed draft and claim, competing preparer and retry rejected",flush=True)
        print("CCPC_MONTHLY_BILLING_DRAFT_PASS: PHP250 one source, durable unique batch and row claims, rollback and edit/cancel protection, no ledger writes",flush=True)
    finally:
        frappe.conf.pop(key,None)
        frappe.db.rollback()


def billing_approval(state_path):
    from datetime import datetime, timedelta
    from unittest.mock import patch
    from frappe.utils import getdate
    from ccpcerp.ccpc_erp import intercompany_batch_approval as approval
    from ccpcerp.ccpc_erp.linked_return_policy import ReturnPolicyError
    from ccpcerp.ccpc_erp.phase1_release_scope import require_billing_disabled, Phase1ScopeError
    state=json.loads(state_path.read_text())
    issuing,requesting=state["company"],"CI Synthetic Beta"
    maker="ci-billing-maker@example.invalid"
    checker="ci-billing-checker@example.invalid"
    both="ci-billing-both@example.invalid"
    prep_key="ccpc_intercompany_batch_review_pairs"
    approve_key="ccpc_intercompany_approval_review_pairs"
    assert not frappe.conf.get(prep_key) and not frappe.conf.get(approve_key)
    batch_dt="Intercompany Material Billing Batch"
    item_dt="Intercompany Material Billing Item"
    names=frappe.get_all(batch_dt,filters={"issuing_company":issuing,"requesting_company":requesting},pluck="name")
    assert len(names)==1
    name=names[0]
    draft=frappe.get_doc(batch_dt,name)
    assert draft.owner==maker and draft.status=="Draft" and draft.total_amount==250
    assert len(draft.items)==1 and not draft.review_approval_digest
    row=draft.items[0]
    after_close=datetime.combine(getdate(draft.period_end)+timedelta(days=1),datetime.min.time()).replace(hour=9)
    assert getdate(approval.now_datetime())<=getdate(draft.period_end),"Current-month fixture expected"
    def full():
        data=snapshot()
        for dt in ("CCPC Material Return","CCPC Material Return Reversal","Sales Invoice","Purchase Invoice",batch_dt,item_dt):
            data[dt]=frappe.get_all(dt,fields=["*"],order_by="name")
        return normalize(data)
    before=full()
    frappe.db.rollback()
    rejected=0
    def denied(operation,actor,kind,reason,baseline,mutate=None):
        nonlocal rejected
        try:
            if mutate:
                mutate()
            frappe.set_user(actor)
            try:
                operation()
            except kind as exc:
                assert reason.lower() in str(exc).lower(),(reason,str(exc))
                rejected+=1
            else:
                raise AssertionError("Invalid approval accepted: "+reason)
        finally:
            frappe.db.rollback()
            frappe.set_user("Administrator")
            frappe.db.rollback()
        assert full()==baseline
        frappe.db.rollback()
    approve=lambda:approval.approve_monthly_batch(name)
    frappe.conf[prep_key]=[[issuing,requesting]]
    try:
        denied(approve,checker,frappe.PermissionError,"approval review is disabled",before)
        frappe.conf[approve_key]=[[requesting,issuing]]
        denied(approve,checker,frappe.PermissionError,"approval review is disabled",before)
        frappe.conf[approve_key]=[[issuing,requesting]]
        denied(approve,maker,frappe.PermissionError,"required explicit role",before)
        denied(approve,"Administrator",frappe.PermissionError,"named billing actor",before)
        denied(approve,checker,ReturnPolicyError,"month must end",before)
        # Only the service clock is simulated, never ledger dates or the real
        # database time. Test real current-month refusal above first.
        with patch.object(approval,"now_datetime",return_value=after_close):
            denied(approve,both,frappe.PermissionError,"two different named users",before,
                mutate=lambda:frappe.db.set_value(batch_dt,name,"owner",both,update_modified=False))
            denied(approve,checker,ReturnPolicyError,"snapshot mismatch",
                before,mutate=lambda:frappe.db.set_value(item_dt,row.name,"frozen_basic_amount",249,update_modified=False))
            denied(approve,checker,ReturnPolicyError,"claim does not belong",
                before,mutate=lambda:frappe.db.delete(item_dt,{"name":row.name}))
            denied(approve,checker,ReturnPolicyError,"draft totals mismatch",
                before,mutate=lambda:frappe.db.set_value(batch_dt,name,"total_amount",249,update_modified=False))
            denied(approve,checker,ReturnPolicyError,"already contains approval",
                before,mutate=lambda:frappe.db.set_value(batch_dt,name,"approved_by",checker,update_modified=False))
            frappe.set_user(checker)
            try:
                digest=approve()
                assert len(digest)==64
                assert frappe.db.get_value(batch_dt,name,"status")=="Approved"
                frappe.db.rollback()
            finally:
                frappe.set_user("Administrator")
                frappe.db.rollback()
            assert full()==before
            frappe.db.rollback()
            frappe.set_user(checker)
            try:
                assert billing_interface_call(issuing,requesting,"approve_batch",name=name)==dict(name=name,status="Approved")
                committed=frappe.db.get_value(batch_dt,name,"review_approval_digest")
                assert committed==digest
                frappe.db.commit()
            finally:
                frappe.db.rollback()
                frappe.set_user("Administrator")
                frappe.db.rollback()
        doc=frappe.get_doc(batch_dt,name)
        assert doc.status=="Approved" and doc.docstatus==0 and doc.owner==maker
        assert doc.approved_by==doc.finalized_by==checker
        assert getdate(doc.approved_on)==getdate(doc.finalized_on)==getdate(after_close)
        assert doc.review_approval_digest==committed and len(committed)==64
        assert not doc.sales_invoice and not doc.purchase_invoice
        after=full()
        for dt in before:
            if dt!=batch_dt:
                assert after[dt]==before[dt],dt
        changed={k for k in before[batch_dt][0] if before[batch_dt][0][k]!=after[batch_dt][0][k]}
        assert changed.issubset({"status","approved_by","approved_on","finalized_by","finalized_on",
                                "review_approval_digest","modified","modified_by"}),changed
        frappe.db.rollback()
        denied(approve,checker,ReturnPolicyError,"Only a controlled Draft",after)
        def direct_edit():
            edited=frappe.get_doc(batch_dt,name)
            edited.approved_by=maker
            edited.save(ignore_permissions=True)
        denied(direct_edit,"Administrator",frappe.PermissionError,"billing",after)
        denied(lambda:frappe.get_doc(batch_dt,name).approve_and_create_invoices(),checker,
            frappe.PermissionError,"billing",after)
        try:
            require_billing_disabled()
        except Phase1ScopeError:
            pass
        else:
            raise AssertionError("Invoice release gate weakened")
        assert rejected==13,rejected
        print("CCPC_MONTHLY_FINANCE_APPROVAL_PASS: actual current-month denial, simulated closed-month independent approval, 13 negative checks, exact rollback and unchanged ledgers",flush=True)
    finally:
        frappe.conf.pop(prep_key,None)
        frappe.conf.pop(approve_key,None)
        frappe.db.rollback()


def prepare_late_issue_fixture(state_path):
    """Create two valid pending issues while the billing batch is still Draft."""
    from frappe.model.workflow import apply_workflow
    from ccpcerp.ccpc_erp.withdrawal_slip_stock import _build_material_issue
    state=json.loads(state_path.read_text())
    issuing,requesting=state["company"],"CI Synthetic Beta"
    issuer,preparer="ci-issuer@example.invalid","ci-preparer@example.invalid"
    batch=frappe.get_doc("Intercompany Material Billing Batch",
        frappe.db.get_value("Intercompany Material Billing Batch",{"issuing_company":issuing,"requesting_company":requesting},"name"))
    assert batch.status=="Draft" and batch.total_amount==250
    buyer_department=batch.items[0].requesting_department
    key="ccpc_intercompany_issue_review_pairs"
    assert not frappe.conf.get(key)
    frappe.conf[key]=[[issuing,requesting]]
    before=snapshot()
    frappe.db.rollback()
    try:
        for label in ("Pending after approval","Draft before approval"):
            frappe.set_user(preparer)
            slip=frappe.get_doc(dict(doctype="Withdrawal Slip",requestor="Synthetic late issue",
                company=issuing,requesting_company=requesting,department=buyer_department,
                work_for_department=state["department"],source_warehouse=state["warehouse"],
                physical_location="Synthetic plant",purpose=label,
                items=[dict(item_code=state["item"],requested_qty=1)])).insert()
            slip=apply_workflow(slip.as_dict(),"Approve & Send to Stockroom")
            frappe.db.commit()
            frappe.set_user(issuer)
            slip=apply_workflow(slip.as_dict(),"Start Review")
            slip.received_by="Synthetic receiver"
            slip.save()
            frappe.db.commit()
            if label=="Draft before approval":
                draft=_build_material_issue(slip)
                draft.insert(ignore_permissions=True)
                assert draft.docstatus==0
                frappe.db.commit()
            frappe.set_user("Administrator")
            frappe.db.rollback()
        for dt in ("GL Entry","Stock Ledger Entry","Bin"):
            assert snapshot()[dt]==before[dt],dt
        assert frappe.db.count("Intercompany Material Billing Batch")==1
        assert frappe.db.count("Intercompany Material Billing Item")==1
        print("CCPC_LATE_ISSUE_FIXTURE_PASS: two pending slips, one native unsubmitted voucher, no ledger writes",flush=True)
    finally:
        frappe.db.rollback()
        frappe.set_user("Administrator")
        frappe.conf.pop(key,None)
        frappe.db.rollback()


def late_issue_guard(state_path):
    from frappe.utils import getdate, add_months
    from ccpcerp.ccpc_erp.withdrawal_slip_stock import issue_withdrawal_slip
    from ccpcerp.ccpc_erp.intercompany_issue_scope import require_open_issue_month
    from ccpcerp.ccpc_erp.phase1_release_scope import require_billing_disabled, Phase1ScopeError
    state=json.loads(state_path.read_text())
    issuing,requesting=state["company"],"CI Synthetic Beta"
    issuer="ci-issuer@example.invalid"
    key="ccpc_intercompany_issue_review_pairs"
    assert not frappe.conf.get(key)
    batch=frappe.get_doc("Intercompany Material Billing Batch",
        frappe.db.get_value("Intercompany Material Billing Batch",{"issuing_company":issuing,"requesting_company":requesting},"name"))
    assert batch.status=="Approved" and batch.review_approval_digest
    assert getdate(batch.period_start)<=getdate()<=getdate(batch.period_end)
    pending=frappe.get_doc("Withdrawal Slip",frappe.db.get_value("Withdrawal Slip",{"purpose":"Pending after approval"},"name"))
    draft_slip=frappe.get_doc("Withdrawal Slip",frappe.db.get_value("Withdrawal Slip",{"purpose":"Draft before approval"},"name"))
    assert pending.status==draft_slip.status=="Stockroom Review"
    assert not frappe.db.exists("Stock Entry",{"withdrawal_slip":pending.name})
    draft_name=frappe.db.get_value("Stock Entry",{"withdrawal_slip":draft_slip.name,"docstatus":0},"name")
    assert draft_name
    def full():
        data=snapshot()
        for dt in ("CCPC Material Return","CCPC Material Return Reversal","Sales Invoice","Purchase Invoice",
                   "Intercompany Material Billing Batch","Intercompany Material Billing Item"):
            data[dt]=frappe.get_all(dt,fields=["*"],order_by="name")
        return normalize(data)
    before=full()
    frappe.db.rollback()
    frappe.conf[key]=[[issuing,requesting]]
    try:
        def denied(operation):
            frappe.set_user(issuer)
            try:
                operation()
            except frappe.ValidationError as exc:
                assert "blocked for a finalized or approved billing month" in str(exc),str(exc)
            else:
                raise AssertionError("Late issue was not blocked")
            finally:
                frappe.db.rollback()
                frappe.set_user("Administrator")
                frappe.db.rollback()
            assert full()==before
            frappe.db.rollback()
        denied(lambda:issue_withdrawal_slip(pending.name))
        def submit_existing():
            doc=frappe.get_doc("Stock Entry",draft_name)
            doc.flags.ignore_permissions=True
            doc.submit()
        denied(submit_existing)
        # Date scoping only: this does not post future-dated transactions.
        frappe.set_user(issuer)
        require_open_issue_month(pending,add_months(getdate(batch.period_start),1))
        require_open_issue_month(frappe._dict(company=issuing,requesting_company=issuing),getdate())
        frappe.db.rollback()
        frappe.set_user("Administrator")
        frappe.db.rollback()
        assert full()==before
        frappe.db.rollback()
        assert frappe.db.count("Intercompany Material Billing Batch")==1
        assert frappe.db.count("Intercompany Material Billing Item")==1
        assert frappe.db.get_value("Stock Entry",draft_name,"docstatus")==0
        try:
            require_billing_disabled()
        except Phase1ScopeError:
            pass
        else:
            raise AssertionError("Invoice release gate weakened")
        print("CCPC_APPROVED_MONTH_LATE_ISSUE_PASS: new endpoint and native draft submission blocked, next-month and same-company scope unaffected, exact financial records preserved",flush=True)
    finally:
        frappe.db.rollback()
        frappe.set_user("Administrator")
        frappe.conf.pop(key,None)
        frappe.db.rollback()


def setup_billing_invoice_masters(state,issuing,requesting,checker):
    """Shared native master fixture, identical to the accepted single-source setup."""
    from frappe.permissions import add_permission
    from erpnext.setup.setup_wizard.operations.install_fixtures import get_preset_records
    # Fresh synthetic master data only, using native validated documents.
    item_key="ccpc_intercompany_recharge_review_item"
    assert not frappe.conf.get(item_key)
    original=frappe.get_doc("Item",state["item"])
    assert original.is_stock_item and original.valuation_method=="Moving Average"
    perpetual={company:frappe.db.get_value("Company",company,"enable_perpetual_inventory")
               for company in (issuing,requesting)}
    assert all(perpetual.values()),"Perpetual inventory must remain enabled in both Companies"
    recharge=frappe.get_doc(dict(doctype="Item",item_code="CI-MATERIAL-RECHARGE",
        item_name="Synthetic consumed material recharge",item_group=original.item_group,
        stock_uom=original.stock_uom,is_stock_item=0,is_fixed_asset=0,
        is_purchase_item=1,is_sales_item=1)).insert()
    assert not recharge.is_stock_item
    for preset in get_preset_records("Philippines"):
        dt=preset.get("doctype")
        if dt not in ("Customer Group","Supplier Group","Territory"):
            continue
        field={"Customer Group":"customer_group_name","Supplier Group":"supplier_group_name","Territory":"territory_name"}[dt]
        if not frappe.db.exists(dt,preset[field]):
            frappe.get_doc(preset).insert()
    for label,buy,sell in (("Standard Buying",1,0),("Standard Selling",0,1)):
        if not frappe.db.exists("Price List",label):
            frappe.get_doc(dict(doctype="Price List",price_list_name=label,enabled=1,buying=buy,selling=sell,currency="PHP")).insert()
        assert frappe.db.get_value("Price List",label,"currency")=="PHP"
    accounts={}
    for company in (issuing,requesting):
        abbr=frappe.db.get_value("Company",company,"abbr")
        center=frappe.db.get_value("Cost Center",{"company":company,"is_group":0,"disabled":0},"name")
        assert center
        frappe.db.set_value("Company",company,"cost_center",center,update_modified=False)
        accounts[company]={}
        for number,label,root,kind in (("1312","Intercompany Receivable","Asset","Receivable"),
            ("2121","Intercompany Payable","Liability","Payable"),("5150","Intercompany Materials Expense","Expense",""),
            ("6050","Intercompany Material Charges","Income","")):
            expected=f"{number} - {label} - {abbr}"
            existing=frappe.db.get_value("Account",{"company":company,"account_number":number},"name")
            assert not existing or existing==expected
            if not existing:
                parent=frappe.db.get_value("Account",{"company":company,"root_type":root,"is_group":1,"disabled":0},"name")
                assert parent
                created=frappe.get_doc(dict(doctype="Account",company=company,account_number=number,
                    account_name=label,parent_account=parent,account_type=kind,is_group=0)).insert()
                assert created.name==expected
            accounts[company][number]=expected
    def party(dt,represented,transacting,account):
        group=dt+" Group"
        group_name=frappe.db.get_value(group,{"is_group":0},"name")
        assert group_name
        field="is_internal_customer" if dt=="Customer" else "is_internal_supplier"
        assert not frappe.db.exists(dt,{field:1,"represents_company":represented})
        values=dict(doctype=dt,represents_company=represented,
                    companies=[dict(company=transacting)],accounts=[dict(company=transacting,account=account)])
        values[field]=1
        values[dt.lower()+"_name"]="CI Internal "+represented
        values[dt.lower()+"_group"]=group_name
        if dt=="Customer":
            values.update(customer_type="Company",territory="Philippines")
        else:
            values["supplier_type"]="Company"
        return frappe.get_doc(values).insert().name
    customer=party("Customer",requesting,issuing,accounts[issuing]["1312"])
    supplier=party("Supplier",issuing,requesting,accounts[requesting]["2121"])
    read_role="CCPC CI Billing Master Read Only"
    if not frappe.db.exists("Role",read_role):
        frappe.get_doc(dict(doctype="Role",role_name=read_role)).insert()
    for dt in ("Account","Item","Customer","Supplier"):
        if not frappe.db.exists("Custom DocPerm",{"parent":dt,"role":read_role,"permlevel":0}):
            add_permission(dt,read_role,0)
        rights=frappe.db.get_value("Custom DocPerm",{"parent":dt,"role":read_role,"permlevel":0},
            ["read","write","create","delete","submit","cancel"],as_dict=True)
        assert rights.read and not any(rights[x] for x in ("write","create","delete","submit","cancel"))
        frappe.clear_cache(doctype=dt)
    user=frappe.get_doc("User",checker)
    assert not any(r.role in ("Accounts User","Accounts Manager","System Manager") for r in user.roles)
    user.add_roles(read_role)
    frappe.db.commit()
    frappe.clear_cache(user=checker)
    frappe.db.rollback()
    return original,recharge,perpetual,accounts,customer,supplier


def paired_invoice_drafts(state_path):
    from datetime import datetime,timedelta
    from unittest.mock import patch
    from frappe.utils import getdate
    from frappe.permissions import add_permission
    from erpnext.setup.setup_wizard.operations.install_fixtures import get_preset_records
    from ccpcerp.ccpc_erp import intercompany_invoice_drafts as service
    from ccpcerp.ccpc_erp.linked_return_policy import ReturnPolicyError
    from ccpcerp.ccpc_erp.doctype.intercompany_material_billing_batch.intercompany_material_billing_batch import IntercompanyMaterialBillingBatch
    state=json.loads(state_path.read_text())
    issuing,requesting=state["company"],"CI Synthetic Beta"
    checker="ci-billing-checker@example.invalid"
    maker="ci-billing-maker@example.invalid"
    prep_key="ccpc_intercompany_batch_review_pairs"
    key="ccpc_intercompany_invoice_draft_review_pairs"
    assert not frappe.conf.get(prep_key) and not frappe.conf.get(key)
    batch_dt="Intercompany Material Billing Batch"
    name=frappe.db.get_value(batch_dt,{"issuing_company":issuing,"requesting_company":requesting},"name")
    batch=frappe.get_doc(batch_dt,name)
    assert batch.status=="Approved" and batch.total_amount==250 and batch.approved_by==checker
    assert not batch.sales_invoice and not batch.purchase_invoice
    item_key="ccpc_intercompany_recharge_review_item"
    original,recharge,perpetual,accounts,customer,supplier=setup_billing_invoice_masters(state,issuing,requesting,checker)

    def full():
        data=snapshot()
        for dt in ("CCPC Material Return","CCPC Material Return Reversal",batch_dt,
                   "Intercompany Material Billing Item","Sales Invoice","Sales Invoice Item",
                   "Purchase Invoice","Purchase Invoice Item","Sales Taxes and Charges","Purchase Taxes and Charges"):
            data[dt]=frappe.get_all(dt,fields=["*"],order_by="name")
        return normalize(data)
    before=full()
    frappe.db.rollback()
    after_close=datetime.combine(getdate(batch.period_end)+timedelta(days=1),datetime.min.time()).replace(hour=10)
    def create():
        try:
            return service.create_paired_invoice_drafts(name)
        except ReturnPolicyError as exc:
            # Only bounded field labels, not actual master names or row values.
            message=str(exc)
            for field in ("recharge_item","source_description","uom","quantity","conversion_factor",
                          "rate","net_amount","account","cost_center","department"):
                if message=="Generated invoice row mismatch: "+field:
                    print("CCPC_INVOICE_DRAFT_ROW_MISMATCH:"+field,flush=True)
            raise
    def denied(op,actor,kind,reason,baseline,mutate=None):
        try:
            if mutate:
                mutate()
            frappe.set_user(actor)
            try:
                op()
            except kind as exc:
                assert reason.lower() in str(exc).lower(),(reason,str(exc))
            else:
                raise AssertionError("Invalid invoice operation accepted: "+reason)
        finally:
            frappe.db.rollback()
            frappe.set_user("Administrator")
            frappe.db.rollback()
        assert full()==baseline
        frappe.db.rollback()
    frappe.conf[prep_key]=[[issuing,requesting]]
    try:
        denied(create,checker,frappe.PermissionError,"draft review is disabled",before)
        frappe.conf[key]=[[issuing,requesting]]
        denied(create,maker,frappe.PermissionError,"required explicit role",before)
        denied(create,checker,ReturnPolicyError,"month must end",before)
        with patch.object(service,"now_datetime",return_value=after_close):
            denied(create,checker,ReturnPolicyError,"Explicit non-stock recharge Item is required",before)
            frappe.conf[item_key]=original.name
            denied(create,checker,ReturnPolicyError,"enabled non-stock sales and purchase Item",before)
            frappe.conf[item_key]=recharge.name
            denied(create,checker,ReturnPolicyError,"fingerprint mismatch",before,
                mutate=lambda:frappe.db.set_value(batch_dt,name,"review_approval_digest","0"*64,update_modified=False))
            def fail_purchase(*args,**kwargs):
                assert frappe.db.count("Sales Invoice")==len(before["Sales Invoice"])+1
                raise RuntimeError("CI injected second invoice failure")
            with patch.object(IntercompanyMaterialBillingBatch,"_build_purchase_invoice",fail_purchase):
                frappe.set_user(checker)
                try:
                    try:
                        create()
                    except RuntimeError as exc:
                        assert str(exc)=="CI injected second invoice failure"
                    else:
                        raise AssertionError("Injected failure not raised")
                    # The service savepoint must already have removed the first invoice.
                    assert frappe.db.count("Sales Invoice")==len(before["Sales Invoice"])
                    assert frappe.db.count("Purchase Invoice")==len(before["Purchase Invoice"])
                    frappe.db.commit()
                finally:
                    frappe.db.rollback()
                    frappe.set_user("Administrator")
                    frappe.db.rollback()
                assert full()==before
                frappe.db.rollback()
            frappe.set_user(checker)
            try:
                result=billing_interface_call(issuing,requesting,"create_invoice_drafts",name=name)
                frappe.db.commit()
            finally:
                frappe.db.rollback()
                frappe.set_user("Administrator")
                frappe.db.rollback()
            batch.reload()
            sales=frappe.get_doc("Sales Invoice",result["sales_invoice"])
            purchase=frappe.get_doc("Purchase Invoice",result["purchase_invoice"])
            assert sales.company==issuing and purchase.company==requesting
            assert sales.customer==customer and purchase.supplier==supplier
            assert sales.debit_to==accounts[issuing]["1312"] and purchase.credit_to==accounts[requesting]["2121"]
            assert sales.items[0].income_account==accounts[issuing]["6050"]
            assert purchase.items[0].expense_account==accounts[requesting]["5150"]
            assert purchase.items[0].department==batch.items[0].requesting_department
            assert sales.inter_company_invoice_reference==purchase.name and purchase.inter_company_invoice_reference==sales.name
            assert batch.sales_invoice==sales.name and batch.purchase_invoice==purchase.name
            assert batch.status=="Approved" and batch.review_approval_digest==before[batch_dt][0]["review_approval_digest"]
            for invoice in (sales,purchase):
                assert invoice.docstatus==0 and not invoice.update_stock and invoice.currency=="PHP"
                assert invoice.grand_total==250 and len(invoice.items)==1 and not invoice.taxes
                assert getdate(invoice.posting_date)==getdate(batch.period_end)
                assert invoice.items[0].qty==2 and invoice.items[0].rate==125
                assert invoice.items[0].item_code==recharge.name
                assert invoice.items[0].description==service._description(batch.items[0])
                assert batch.items[0].item_code==original.name
            assert frappe.db.get_value("Item",original.name,"is_stock_item")==1
            assert all(frappe.db.get_value("Company",company,"enable_perpetual_inventory")==value
                       for company,value in perpetual.items())
            after=full()
            for dt in before:
                if dt not in (batch_dt,"Sales Invoice","Sales Invoice Item","Purchase Invoice","Purchase Invoice Item"):
                    assert after[dt]==before[dt],dt
            assert len(after["Sales Invoice"])==len(before["Sales Invoice"])+1
            assert len(after["Purchase Invoice"])==len(before["Purchase Invoice"])+1
            frappe.db.rollback()
            denied(create,checker,ReturnPolicyError,"already exist",after)
            for dt,invoice in (("Sales Invoice",sales),("Purchase Invoice",purchase)):
                def edit():
                    doc=frappe.get_doc(dt,invoice.name)
                    doc.remarks="Unauthorized change"
                    doc.save(ignore_permissions=True)
                def submit():
                    doc=frappe.get_doc(dt,invoice.name)
                    doc.flags.ignore_permissions=True
                    doc.submit()
                denied(edit,"Administrator",frappe.PermissionError,"review invoice is protected",after)
                denied(submit,"Administrator",frappe.PermissionError,"review invoice is protected",after)
        print("CCPC_PAIRED_INVOICE_DRAFTS_PASS: native reciprocal PHP250 non-stock recharge drafts, original material trace and exact account and department mapping, second insert rollback, duplicate and direct posting blocked, no ledger writes",flush=True)
    finally:
        frappe.db.rollback()
        frappe.set_user("Administrator")
        frappe.conf.pop(prep_key,None)
        frappe.conf.pop(key,None)
        frappe.conf.pop(item_key,None)
        frappe.db.rollback()


def paired_invoice_posting(state_path):
    from datetime import datetime,timedelta
    from unittest.mock import patch
    from frappe.utils import getdate
    from ccpcerp.ccpc_erp import intercompany_invoice_drafts as drafts
    from ccpcerp.ccpc_erp import intercompany_invoice_posting as posting
    from ccpcerp.ccpc_erp.linked_return_policy import ReturnPolicyError
    state=json.loads(state_path.read_text())
    issuing,requesting=state["company"],"CI Synthetic Beta"
    checker="ci-billing-checker@example.invalid"
    maker="ci-billing-maker@example.invalid"
    prep_key="ccpc_intercompany_batch_review_pairs"
    draft_key="ccpc_intercompany_invoice_draft_review_pairs"
    post_key="ccpc_intercompany_invoice_post_review_pairs"
    item_key="ccpc_intercompany_recharge_review_item"
    assert not any(frappe.conf.get(k) for k in (prep_key,draft_key,post_key,item_key))
    dt="Intercompany Material Billing Batch"
    name=frappe.db.get_value(dt,{"issuing_company":issuing,"requesting_company":requesting},"name")
    batch=frappe.get_doc(dt,name)
    assert batch.status=="Approved" and batch.total_amount==250
    sales_name,purchase_name=batch.sales_invoice,batch.purchase_invoice
    sales=frappe.get_doc("Sales Invoice",sales_name)
    purchase=frappe.get_doc("Purchase Invoice",purchase_name)
    assert sales.docstatus==purchase.docstatus==0
    assert sales.items[0].item_code==purchase.items[0].item_code=="CI-MATERIAL-RECHARGE"
    def full():
        data=snapshot()
        for table in ("CCPC Material Return","CCPC Material Return Reversal",dt,
                      "Intercompany Material Billing Item","Sales Invoice","Sales Invoice Item",
                      "Purchase Invoice","Purchase Invoice Item","Sales Taxes and Charges",
                      "Purchase Taxes and Charges","Payment Ledger Entry"):
            data[table]=frappe.get_all(table,fields=["*"],order_by="name")
        return normalize(data)
    before=full()
    frappe.db.rollback()
    after_close=datetime.combine(getdate(batch.period_end)+timedelta(days=1),datetime.min.time()).replace(hour=11)
    submit=lambda:posting.submit_paired_invoices(name)
    def denied(op,actor,kind,reason,baseline,mutate=None):
        try:
            if mutate:
                mutate()
            frappe.set_user(actor)
            try:
                op()
            except kind as exc:
                assert reason.lower() in str(exc).lower(),(reason,str(exc))
            else:
                raise AssertionError("Invalid posting accepted: "+reason)
        finally:
            frappe.db.rollback()
            frappe.set_user("Administrator")
            frappe.db.rollback()
        assert full()==baseline
        frappe.db.rollback()
    frappe.conf[prep_key]=frappe.conf[draft_key]=[[issuing,requesting]]
    frappe.conf[item_key]="CI-MATERIAL-RECHARGE"
    try:
        denied(submit,checker,ReturnPolicyError,"month must end",before)
        with patch.object(drafts,"now_datetime",return_value=after_close):
            denied(submit,checker,frappe.PermissionError,"posting review is disabled",before)
            frappe.conf[post_key]=[[requesting,issuing]]
            denied(submit,checker,frappe.PermissionError,"posting review is disabled",before)
            frappe.conf[post_key]=[[issuing,requesting]]
            denied(submit,maker,frappe.PermissionError,"required explicit role",before)
            denied(submit,checker,ReturnPolicyError,"fingerprint mismatch",before,
                mutate=lambda:frappe.db.set_value(dt,name,"review_approval_digest","0"*64,update_modified=False))
            denied(submit,checker,ReturnPolicyError,"row mismatch: account",before,
                mutate=lambda:frappe.db.set_value("Purchase Invoice Item",purchase.items[0].name,
                    "expense_account",sales.items[0].income_account,update_modified=False))
            original_submit=posting._native_submit
            def fail_second(doc,batch):
                if doc.doctype=="Purchase Invoice":
                    assert frappe.db.get_value("Sales Invoice",sales_name,"docstatus")==1
                    assert frappe.db.count("GL Entry",{"voucher_type":"Sales Invoice","voucher_no":sales_name,"is_cancelled":0})>0
                    raise RuntimeError("CI injected second submission failure")
                return original_submit(doc,batch)
            with patch.object(posting,"_native_submit",fail_second):
                frappe.set_user(checker)
                try:
                    try:
                        submit()
                    except RuntimeError as exc:
                        assert str(exc)=="CI injected second submission failure"
                    else:
                        raise AssertionError("Injected submission failure missing")
                    assert frappe.db.get_value("Sales Invoice",sales_name,"docstatus")==0
                    assert frappe.db.get_value("Purchase Invoice",purchase_name,"docstatus")==0
                    assert frappe.db.count("GL Entry",{"voucher_no":["in",[sales_name,purchase_name]]})==0
                    frappe.db.commit()
                finally:
                    frappe.db.rollback()
                    frappe.set_user("Administrator")
                    frappe.db.rollback()
                assert full()==before
                frappe.db.rollback()
            # The same authorized checker may double-click or retry through
            # two independent sessions. Hold the first posted pair uncommitted
            # until the second transaction demonstrably waits on its lock.
            import subprocess, select, time, re
            race_code="import sys,frappe\nfrom datetime import datetime\nfrom unittest.mock import patch\nfrom ccpcerp.ccpc_erp import intercompany_invoice_drafts as drafts\nfrom ccpcerp.ccpc_erp import intercompany_invoice_posting as posting\nfrom ccpcerp.ccpc_erp.linked_return_policy import ReturnPolicyError\nsite,db,actor,issuing,requesting,name,sales,purchase,clock=sys.argv[1:]\nassert site=='ci-upgrade.localhost' and db=='ci_ccpc_cross_run_upgrade'\nfrappe.init(site,sites_path='.')\nfrappe.connect()\ntry:\n    assert frappe.db.sql('SELECT DATABASE()')[0][0]==db\n    assert frappe.conf.pause_scheduler and frappe.conf.disable_scheduler\n    for key in ('ccpc_intercompany_batch_review_pairs','ccpc_intercompany_invoice_draft_review_pairs','ccpc_intercompany_invoice_post_review_pairs'):\n        frappe.conf[key]=[[issuing,requesting]]\n    frappe.conf['ccpc_intercompany_recharge_review_item']='CI-MATERIAL-RECHARGE'\n    frappe.set_user(actor)\n    batch_dt='Intercompany Material Billing Batch'\n    assert frappe.db.get_value(batch_dt,name,'status')=='Approved'\n    assert frappe.db.get_value('Sales Invoice',sales,'docstatus')==0\n    assert frappe.db.get_value('Purchase Invoice',purchase,'docstatus')==0\n    print('CCPC_POST_RACE_READY:'+str(frappe.db.sql('SELECT CONNECTION_ID()')[0][0]),flush=True)\n    with patch.object(drafts,'now_datetime',return_value=datetime.fromisoformat(clock)):\n        try:\n            posting.submit_paired_invoices(name)\n        except frappe.QueryDeadlockError as exc:\n            cause=exc.__cause__\n            code=cause.args[0] if cause and cause.args and isinstance(cause.args[0],int) else 0\n            table=next((label for raw,label in (('tabUser','user'),('tabCompany','company'),\n                ('tabIntercompany Material Billing Batch','batch')) if cause and raw in str(cause)), 'other')\n            print('CCPC_POST_RACE_CONFLICT:'+str(code)+':'+table,flush=True)\n            assert code==1213 or (code==1020 and table in ('user','company','batch'))\n            frappe.db.rollback()\n        except ReturnPolicyError as exc:\n            assert 'Approved batch' in str(exc)\n            frappe.db.rollback()\n            print('CCPC_POST_RACE_POLICY_DENIED',flush=True)\n        else:\n            frappe.db.rollback()\n            raise AssertionError('Concurrent invoice posting accepted')\n        assert frappe.db.get_value(batch_dt,name,'status')=='Invoiced'\n        for dt,voucher in (('Sales Invoice',sales),('Purchase Invoice',purchase)):\n            assert frappe.db.get_value(dt,voucher,'docstatus')==1\n            assert frappe.db.get_value(dt,voucher,'outstanding_amount')==250\n            assert frappe.db.count('GL Entry',{'voucher_type':dt,'voucher_no':voucher,'is_cancelled':0})==2\n            assert frappe.db.count('Payment Ledger Entry',{'voucher_type':dt,'voucher_no':voucher,'delinked':0})==1\n        frappe.db.rollback()\n        try:\n            posting.submit_paired_invoices(name)\n        except ReturnPolicyError as exc:\n            assert 'Approved batch' in str(exc)\n            frappe.db.rollback()\n        else:\n            frappe.db.rollback()\n            raise AssertionError('Fresh duplicate posting accepted')\n    print('CCPC_POST_RACE_LOSER_AND_RETRY_REJECTED',flush=True)\nfinally:\n    frappe.destroy()"
            competitor=None
            frappe.set_user(checker)
            try:
                assert billing_interface_call(issuing,requesting,"post_invoices",name=name)==dict(sales_invoice=sales_name,purchase_invoice=purchase_name)
                competitor=subprocess.Popen([sys.executable,"-B","-c",race_code,SITE,DB,checker,issuing,requesting,
                    name,sales_name,purchase_name,after_close.isoformat()],
                    stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
                connection=None
                deadline=time.monotonic()+30
                while time.monotonic()<deadline:
                    if not select.select([competitor.stdout],[],[],1)[0]:
                        continue
                    line=competitor.stdout.readline()
                    if line.startswith("CCPC_POST_RACE_READY:"):
                        connection=int(line.split(":",1)[1])
                        break
                    if not line:
                        break
                assert connection is not None,"Competing posting did not reach pre-commit read"
                assert connection!=frappe.db.sql("SELECT CONNECTION_ID()")[0][0]
                blocked=False
                deadline=time.monotonic()+20
                while time.monotonic()<deadline:
                    for process in frappe.db.sql("SHOW FULL PROCESSLIST",as_dict=True):
                        query=process.get("Info") or ""
                        if int(process.get("Id") or 0)==connection and "tabUser" in query and "FOR UPDATE" in query.upper():
                            blocked=True
                            break
                    if blocked:
                        break
                    assert competitor.poll() is None,"Competing posting exited before lock contention"
                    time.sleep(0.1)
                assert blocked,"Actual checker User lock contention not observed"
                print("CCPC_POST_RACE_LOCK_OBSERVED",flush=True)
                frappe.db.commit()
                output,errors=competitor.communicate(timeout=45)
                for marker in output.splitlines():
                    if re.fullmatch(r"CCPC_POST_RACE_(?:CONFLICT:[0-9]+:(?:user|company|batch|other)|POLICY_DENIED|LOSER_AND_RETRY_REJECTED)",marker):
                        print(marker,flush=True)
                if competitor.returncode:
                    print("CCPC_POST_RACE_CHILD_EXIT:"+str(competitor.returncode),flush=True)
                    print("CCPC_POST_RACE_CHILD_ERROR_CLASSES:"+str(re.findall(r"(?m)^([A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception)):",errors)[-4:]),flush=True)
                    print("CCPC_POST_RACE_CHILD_FRAMES:"+str(re.findall(r'File "[^"]*?([A-Za-z0-9_.-]+\.py|<string>)", line (\d+), in ([A-Za-z0-9_<>]+)',errors)[-10:]),flush=True)
                assert competitor.returncode==0 and "CCPC_POST_RACE_LOSER_AND_RETRY_REJECTED" in output.splitlines(),"Competing posting or retry failed"
            finally:
                if competitor is not None and competitor.poll() is None:
                    competitor.kill()
                    competitor.communicate()
                frappe.db.rollback()
                frappe.set_user("Administrator")
                frappe.db.rollback()
            batch.reload()
            sales.reload()
            purchase.reload()
            assert batch.status=="Invoiced" and batch.review_approval_digest==before[dt][0]["review_approval_digest"]
            assert sales.docstatus==purchase.docstatus==1
            assert sales.inter_company_invoice_reference==purchase.name and purchase.inter_company_invoice_reference==sales.name
            assert sales.outstanding_amount==purchase.outstanding_amount==250
            after=full()
            for table in before:
                if table not in (dt,"Sales Invoice","Sales Invoice Item","Purchase Invoice","Purchase Invoice Item",
                                 "GL Entry","Payment Ledger Entry"):
                    assert after[table]==before[table],table
            for table in ("GL Entry","Payment Ledger Entry"):
                prior={row["name"]:row for row in before[table]}
                current={row["name"]:row for row in after[table]}
                assert all(current.get(k)==v for k,v in prior.items()),table
                new=[row for k,row in current.items() if k not in prior]
                assert new and all(row["voucher_no"] in (sales_name,purchase_name) for row in new),table
            gl=[row for row in after["GL Entry"] if row["voucher_no"] in (sales_name,purchase_name)]
            from decimal import Decimal
            def balance(voucher,account):
                return sum((Decimal(str(row["debit"]))-Decimal(str(row["credit"])) for row in gl
                            if row["voucher_no"]==voucher and row["account"]==account),Decimal(0))
            assert balance(sales_name,sales.debit_to)==250
            assert balance(sales_name,sales.items[0].income_account)==-250
            assert balance(purchase_name,purchase.credit_to)==-250
            assert balance(purchase_name,purchase.items[0].expense_account)==250
            for invoice,account,party,account_type,party_type in (
                    (sales,sales.debit_to,sales.customer,"Receivable","Customer"),
                    (purchase,purchase.credit_to,purchase.supplier,"Payable","Supplier")):
                ple=[row for row in after["Payment Ledger Entry"] if row["voucher_type"]==invoice.doctype and row["voucher_no"]==invoice.name]
                assert len(ple)==1 and not ple[0]["delinked"] and ple[0]["docstatus"]==1
                assert ple[0]["account"]==account and ple[0]["party"]==party and ple[0]["company"]==invoice.company
                assert ple[0]["account_type"]==account_type and ple[0]["party_type"]==party_type
                assert ple[0]["against_voucher_type"]==invoice.doctype and ple[0]["against_voucher_no"]==invoice.name
                assert ple[0]["account_currency"]=="PHP"
                assert Decimal(str(ple[0]["amount"]))==Decimal(str(ple[0]["amount_in_account_currency"]))==250
            assert len(gl)==4
            print("CCPC_PAIRED_PAYMENT_LEDGER_EXACT_PASS: two active self-referenced PHP250 outstanding entries, exact parties and accounts",flush=True)
            print("CCPC_PAIRED_POSTING_CONCURRENCY_PASS: one committed pair, four GL rows, two Payment Ledger rows, loser and fresh retry rejected",flush=True)
            assert all(row["department"]==batch.items[0].requesting_department for row in gl
                       if row["voucher_no"]==purchase_name and row["account"]==purchase.items[0].expense_account)
            frappe.db.rollback()
            denied(submit,checker,ReturnPolicyError,"Approved batch",after)
            for invoice in (sales,purchase):
                def cancel():
                    doc=frappe.get_doc(invoice.doctype,invoice.name)
                    doc.flags.ignore_permissions=True
                    doc.cancel()
                denied(cancel,"Administrator",frappe.PermissionError,"review invoice is protected",after)
        print("CCPC_PAIRED_INVOICE_POSTING_PASS: actual reciprocal PHP250 submitted invoices, exact receivable/payable/income/department expense GL, payment ledger, no stock movement, second submission rollback and replay blocked",flush=True)
    finally:
        frappe.db.rollback()
        frappe.set_user("Administrator")
        for key in (prep_key,draft_key,post_key,item_key):
            frappe.conf.pop(key,None)
        frappe.db.rollback()


def native_correction_cash_accounts(companies):
    """Synthetic cash accounts only; create before financial snapshot."""
    accounts={}
    for company in companies:
        cash=frappe.db.get_value("Account",{"company":company,"account_type":"Cash",
            "is_group":0,"disabled":0,"account_currency":"PHP"},"name")
        if not cash:
            parent=frappe.db.get_value("Account",{"company":company,"root_type":"Asset",
                "is_group":1,"disabled":0},"name")
            assert parent
            cash=frappe.get_doc(dict(doctype="Account",company=company,
                account_name="CI Correction Cash",parent_account=parent,
                account_type="Cash",account_currency="PHP",is_group=0)).insert().name
        accounts[company]=cash
    frappe.db.commit()
    return accounts


def native_correction_payment(invoice,amount,cash):
    """Real ERPNext Payment Entry and allocation, no fabricated ledger rows."""
    from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry
    from frappe.utils import getdate
    assert frappe.session.user=="Administrator"
    day=getdate(invoice.posting_date)
    pe=get_payment_entry(invoice.doctype,invoice.name,party_amount=amount,bank_account=cash,
                         reference_date=day)
    pe.posting_date=day
    pe.reference_no="CI-CORRECTION-PAYMENT"
    pe.reference_date=day
    assert pe.company==invoice.company and pe.paid_amount==pe.received_amount==amount
    assert len(pe.references)==1 and pe.references[0].reference_doctype==invoice.doctype
    assert pe.references[0].reference_name==invoice.name and pe.references[0].allocated_amount==amount
    pe.insert()
    pe.submit()
    assert pe.docstatus==1
    assert frappe.db.get_value(invoice.doctype,invoice.name,"outstanding_amount")==250-amount
    gl=frappe.get_all("GL Entry",filters={"voucher_type":"Payment Entry","voucher_no":pe.name},
                      fields=["account","debit","credit","company","is_cancelled"])
    party_account=invoice.debit_to if invoice.doctype=="Sales Invoice" else invoice.credit_to
    expected={cash:(amount,0),party_account:(0,amount)} if invoice.doctype=="Sales Invoice" else {
              cash:(0,amount),party_account:(amount,0)}
    assert len(gl)==2 and all(row.company==invoice.company and not row.is_cancelled for row in gl)
    assert {row.account:(row.debit,row.credit) for row in gl}==expected
    ple=frappe.get_all("Payment Ledger Entry",filters={"voucher_type":"Payment Entry","voucher_no":pe.name},
                       fields=["*"])
    assert len(ple)==1 and ple[0].company==invoice.company and ple[0].account==party_account
    assert ple[0].against_voucher_type==invoice.doctype and ple[0].against_voucher_no==invoice.name
    assert ple[0].amount==ple[0].amount_in_account_currency==-amount and not ple[0].delinked
    return pe.name


def billing_correction_preflight(state_path):
    from datetime import datetime,timedelta
    from unittest.mock import patch
    from frappe.utils import getdate
    from erpnext.controllers.sales_and_purchase_return import make_return_doc
    from ccpcerp.ccpc_erp import intercompany_invoice_drafts as drafts
    from ccpcerp.ccpc_erp.intercompany_billing_correction import read_billing_correction_context
    from ccpcerp.ccpc_erp.linked_return_policy import ReturnPolicyError
    state=json.loads(state_path.read_text())
    issuing,requesting=state["company"],"CI Synthetic Beta"
    checker="ci-billing-checker@example.invalid"
    maker="ci-billing-maker@example.invalid"
    prep_key="ccpc_intercompany_batch_review_pairs"
    draft_key="ccpc_intercompany_invoice_draft_review_pairs"
    correction_key="ccpc_intercompany_correction_review_pairs"
    item_key="ccpc_intercompany_recharge_review_item"
    keys=(prep_key,draft_key,correction_key,item_key)
    assert not any(frappe.conf.get(key) for key in keys)
    batch_dt="Intercompany Material Billing Batch"
    name=frappe.db.get_value(batch_dt,{"issuing_company":issuing,"requesting_company":requesting},"name")
    batch=frappe.get_doc(batch_dt,name)
    assert batch.status=="Invoiced" and batch.total_amount==250
    sales=frappe.get_doc("Sales Invoice",batch.sales_invoice)
    purchase=frappe.get_doc("Purchase Invoice",batch.purchase_invoice)
    assert sales.docstatus==purchase.docstatus==1
    cash=native_correction_cash_accounts((issuing,requesting))
    def full():
        data=snapshot()
        for dt in ("CCPC Material Return","CCPC Material Return Reversal",batch_dt,
                   "Intercompany Material Billing Item","Sales Invoice","Sales Invoice Item",
                   "Purchase Invoice","Purchase Invoice Item","Payment Ledger Entry",
                   "Sales Taxes and Charges","Purchase Taxes and Charges","Payment Entry","Payment Entry Reference"):
            data[dt]=frappe.get_all(dt,fields=["*"],order_by="name")
        return normalize(data)
    before=full()
    frappe.db.rollback()
    after_close=datetime.combine(getdate(batch.period_end)+timedelta(days=1),datetime.min.time()).replace(hour=12)
    read=lambda:read_billing_correction_context(name)
    rejected=0
    def denied(op,actor,kind,reason,mutate=None):
        nonlocal rejected
        try:
            if mutate:
                mutate()
            frappe.set_user(actor)
            try:
                op()
            except kind as exc:
                assert reason.lower() in str(exc).lower(),(reason,str(exc))
                rejected+=1
            else:
                raise AssertionError("Invalid correction accepted: "+reason)
        finally:
            frappe.db.rollback()
            frappe.set_user("Administrator")
            frappe.db.rollback()
        assert full()==before
        frappe.db.rollback()
    frappe.conf[prep_key]=frappe.conf[draft_key]=[[issuing,requesting]]
    frappe.conf[item_key]="CI-MATERIAL-RECHARGE"
    try:
        with patch.object(drafts,"now_datetime",return_value=after_close):
            denied(read,checker,frappe.PermissionError,"correction review is disabled")
            frappe.conf[correction_key]=[[requesting,issuing]]
            denied(read,checker,frappe.PermissionError,"correction review is disabled")
            frappe.conf[correction_key]=[[issuing,requesting]]
            denied(read,maker,frappe.PermissionError,"required explicit role")
            denied(read,"Administrator",frappe.PermissionError,"named billing actor")
            denied(read,checker,ReturnPolicyError,"fingerprint mismatch",
                lambda:frappe.db.set_value(batch_dt,name,"review_approval_digest","0"*64,update_modified=False))
            denied(read,checker,ReturnPolicyError,"completely unpaid",
                lambda:frappe.db.set_value("Sales Invoice",sales.name,"outstanding_amount",125,update_modified=False))
            denied(read,checker,ReturnPolicyError,"completely unpaid",
                lambda:frappe.db.set_value("Purchase Invoice",purchase.name,"outstanding_amount",0,update_modified=False))
            sale_ple=frappe.db.get_value("Payment Ledger Entry",{"voucher_type":"Sales Invoice","voucher_no":sales.name},"name")
            purchase_ple=frappe.db.get_value("Payment Ledger Entry",{"voucher_type":"Purchase Invoice","voucher_no":purchase.name},"name")
            assert sale_ple and purchase_ple
            frappe.db.rollback()
            denied(read,checker,ReturnPolicyError,"Payment Ledger",
                lambda:frappe.db.set_value("Payment Ledger Entry",sale_ple,"amount",249,update_modified=False))
            denied(read,checker,ReturnPolicyError,"Prior payment or adjustment history",
                lambda:frappe.db.set_value("Payment Ledger Entry",purchase_ple,
                    {"against_voucher_type":"Sales Invoice","against_voucher_no":sales.name},update_modified=False))
            denied(read,checker,ReturnPolicyError,"Prior credit or debit note history",
                lambda:frappe.db.set_value("Sales Invoice",sales.name,"return_against",sales.name,update_modified=False))
            # Actual partial and full payments on each original; rollback the
            # synthetic payment after observing native correction rejection.
            for original in (sales,purchase):
                for amount in (125,250):
                    try:
                        native_correction_payment(original,amount,cash[original.company])
                        frappe.set_user(checker)
                        try:
                            read()
                        except ReturnPolicyError as exc:
                            assert "completely unpaid" in str(exc)
                        else:
                            raise AssertionError("Actual paid invoice accepted for full correction")
                    finally:
                        frappe.db.rollback()
                        frappe.set_user("Administrator")
                        frappe.db.rollback()
                    assert full()==before
                    frappe.db.rollback()
            print("CCPC_NATIVE_PAYMENT_PREFLIGHT_PASS: actual partial and full payments on both original invoices rejected, exact GL/PLE and rollback",flush=True)
            frappe.set_user(checker)
            try:
                context=read()
                assert context==dict(batch=name,sales_invoice=sales.name,purchase_invoice=purchase.name,
                    issuing_company=issuing,requesting_company=requesting,original_amount_cents=25000,
                    maximum_full_credit_cents=25000,approval_digest=batch.review_approval_digest,
                    scope="unpaid_full_billing_only")
                assert read()==context
            finally:
                frappe.db.rollback()
                frappe.set_user("Administrator")
                frappe.db.rollback()
            assert full()==before
            frappe.db.rollback()
        # Guard applies even without enabling a correction review scope.
        frappe.conf.pop(correction_key,None)
        for original in (sales,purchase):
            def direct_return():
                doc=make_return_doc(original.doctype,original.name)
                assert doc.is_return and doc.return_against==original.name
                doc.insert(ignore_permissions=True)
            denied(direct_return,"Administrator",frappe.PermissionError,"Direct return against a paired billing invoice is disabled")
            def direct_mapping():
                doc=frappe.copy_doc(original)
                doc.docstatus=0
                doc.is_return=0
                doc.return_against=None
                doc.inter_company_invoice_reference=original.inter_company_invoice_reference
                doc.insert(ignore_permissions=True)
            denied(direct_mapping,"Administrator",frappe.PermissionError,"External mapping against a paired billing invoice is disabled")
        assert rejected==14,rejected
        print("CCPC_BILLING_CORRECTION_PREFLIGHT_PASS: original unpaid PHP250 pair, 14 negative checks, direct native return/mapping blocked, all financial records unchanged",flush=True)
    finally:
        frappe.db.rollback()
        frappe.set_user("Administrator")
        for key in keys:
            frappe.conf.pop(key,None)
        frappe.db.rollback()



def commit_correction_race(mode,actor,issuing,requesting,batch,request,clock,day):
    """Winner has already written uncommitted state; require real lock contention."""
    import subprocess,select,time,re
    assert mode in ("REQUEST","APPROVAL","POSTING")
    assert actor!=frappe.session.user
    lock_table="tabCompany"
    race_code="import sys,frappe\nfrom datetime import datetime\nfrom unittest.mock import patch\nfrom ccpcerp.ccpc_erp import intercompany_invoice_drafts as invoices\nfrom ccpcerp.ccpc_erp import intercompany_correction_request as requests\nfrom ccpcerp.ccpc_erp import intercompany_correction_posting as posting\nfrom ccpcerp.ccpc_erp.linked_return_policy import ReturnPolicyError\nsite,db,mode,actor,issuing,requesting,batch,request,clock,day=sys.argv[1:]\nassert site==\"ci-upgrade.localhost\" and db==\"ci_ccpc_cross_run_upgrade\"\nassert mode in (\"REQUEST\",\"APPROVAL\",\"POSTING\")\nfrappe.init(site,sites_path=\".\")\nfrappe.connect()\ntry:\n    assert frappe.db.sql(\"SELECT DATABASE()\")[0][0]==db\n    assert frappe.conf.pause_scheduler and frappe.conf.disable_scheduler\n    for key in (\"ccpc_intercompany_batch_review_pairs\",\"ccpc_intercompany_invoice_draft_review_pairs\",\n                \"ccpc_intercompany_correction_review_pairs\",\"ccpc_intercompany_correction_draft_review_pairs\",\n                \"ccpc_intercompany_correction_post_review_pairs\"):\n        frappe.conf[key]=[[issuing,requesting]]\n    frappe.conf[\"ccpc_intercompany_recharge_review_item\"]=\"CI-MATERIAL-RECHARGE\"\n    frappe.set_user(actor)\n    dt=requests.REQUEST\n    if mode==\"REQUEST\":\n        assert frappe.db.count(dt,{\"billing_batch\":batch})==0\n        op=lambda:requests.request_billing_correction(batch,\"ci-concurrent-correction-002\",\"Synthetic competing correction request\")\n        reason=\"already exists\"\n        expected=\"Requested\"\n    elif mode==\"APPROVAL\":\n        assert frappe.db.get_value(dt,request,\"status\")==\"Requested\"\n        op=lambda:requests.approve_billing_correction(request)\n        reason=\"unapproved correction request\"\n        expected=\"Approved\"\n    else:\n        assert frappe.db.get_value(dt,request,\"status\")==\"Drafted\"\n        op=lambda:posting.submit_correction_pair(request)\n        reason=\"completely unpaid\"\n        expected=\"Posted\"\n    if mode in (\"APPROVAL\",\"POSTING\") and actor==\"ci-billing-both@example.invalid\":\n        reason=\"original Finance checker required\"\n    print(\"CCPC_CORRECTION_RACE_READY:\"+str(frappe.db.sql(\"SELECT CONNECTION_ID()\")[0][0]),flush=True)\n    with patch.object(invoices,\"now_datetime\",return_value=datetime.fromisoformat(clock)), patch.object(posting,\"nowdate\",return_value=day):\n        try:\n            op()\n        except frappe.QueryDeadlockError as exc:\n            cause=exc.__cause__\n            code=cause.args[0] if cause and cause.args and isinstance(cause.args[0],int) else 0\n            table=next((label for raw,label in ((\"tabUser\",\"user\"),(\"tabCompany\",\"company\"),\n                (\"tabIntercompany Material Billing Batch\",\"batch\"),(\"tabCCPC Billing Correction Request\",\"request\"),\n                (\"tabSales Invoice\",\"sales\"),(\"tabPurchase Invoice\",\"purchase\")) if cause and raw in str(cause)),\"other\")\n            print(\"CCPC_CORRECTION_RACE_CONFLICT:\"+str(code)+\":\"+table,flush=True)\n            assert code==1213 or (code==1020 and table in (\"user\",\"company\",\"batch\",\"request\",\"sales\",\"purchase\"))\n            frappe.db.rollback()\n        except ReturnPolicyError as exc:\n            assert reason in str(exc)\n            frappe.db.rollback()\n            print(\"CCPC_CORRECTION_RACE_POLICY_DENIED\",flush=True)\n        else:\n            frappe.db.rollback()\n            raise AssertionError(\"Concurrent correction unexpectedly succeeded\")\n        assert frappe.db.count(dt,{\"billing_batch\":batch})==1\n        assert frappe.db.get_value(dt,request,\"status\")==expected\n        frappe.db.rollback()\n        try:\n            op()\n        except ReturnPolicyError as exc:\n            assert reason in str(exc)\n            frappe.db.rollback()\n        else:\n            frappe.db.rollback()\n            raise AssertionError(\"Fresh duplicate correction unexpectedly succeeded\")\n    print(\"CCPC_CORRECTION_RACE_LOSER_AND_RETRY_REJECTED\",flush=True)\nfinally:\n    frappe.destroy()\n"
    competitor=subprocess.Popen([sys.executable,"-B","-c",race_code,SITE,DB,mode,actor,issuing,requesting,
        batch,request,clock.isoformat(),str(day)],stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
    try:
        connection=None
        deadline=time.monotonic()+30
        while time.monotonic()<deadline:
            if not select.select([competitor.stdout],[],[],1)[0]:
                continue
            line=competitor.stdout.readline()
            if line.startswith("CCPC_CORRECTION_RACE_READY:"):
                connection=int(line.split(":",1)[1])
                break
            if not line:
                break
        assert connection is not None,"Correction peer did not reach pre-commit read"
        assert connection!=frappe.db.sql("SELECT CONNECTION_ID()")[0][0]
        blocked=False
        deadline=time.monotonic()+20
        while time.monotonic()<deadline:
            for process in frappe.db.sql("SHOW FULL PROCESSLIST",as_dict=True):
                query=process.get("Info") or ""
                if int(process.get("Id") or 0)==connection and lock_table in query and "FOR UPDATE" in query.upper():
                    blocked=True
                    break
            if blocked:
                break
            assert competitor.poll() is None,"Correction peer exited before lock contention"
            time.sleep(0.1)
        assert blocked,"Actual distinct-user correction Company lock contention not observed"
        print("CCPC_CORRECTION_"+mode+"_RACE_LOCK_OBSERVED",flush=True)
        frappe.db.commit()
        output,errors=competitor.communicate(timeout=45)
        for marker in output.splitlines():
            if re.fullmatch(r"CCPC_CORRECTION_RACE_(?:CONFLICT:[0-9]+:(?:user|company|batch|request|sales|purchase|other)|POLICY_DENIED|LOSER_AND_RETRY_REJECTED)",marker):
                print(marker,flush=True)
        if competitor.returncode:
            print("CCPC_CORRECTION_RACE_CHILD_EXIT:"+str(competitor.returncode),flush=True)
            print("CCPC_CORRECTION_RACE_CHILD_ERROR_CLASSES:"+str(re.findall(r"(?m)^([A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception)):",errors)[-4:]),flush=True)
            print("CCPC_CORRECTION_RACE_CHILD_FRAMES:"+str(re.findall(r'File "[^"]*?([A-Za-z0-9_.-]+\\.py|<string>)", line (\\d+), in ([A-Za-z0-9_<>]+)',errors)[-10:]),flush=True)
        assert competitor.returncode==0 and "CCPC_CORRECTION_RACE_LOSER_AND_RETRY_REJECTED" in output.splitlines()
        print("CCPC_CORRECTION_"+mode+"_CONCURRENCY_PASS",flush=True)
        print("CCPC_CORRECTION_"+mode+"_DISTINCT_USER_PASS",flush=True)
    finally:
        if competitor.poll() is None:
            competitor.kill()
            competitor.communicate()


def correction_request(state_path):
    from datetime import datetime,timedelta
    from unittest.mock import patch
    from frappe.utils import getdate
    from ccpcerp.ccpc_erp import intercompany_invoice_drafts as drafts
    from ccpcerp.ccpc_erp.intercompany_correction_request import request_billing_correction, approve_billing_correction, REQUEST
    from ccpcerp.ccpc_erp.linked_return_policy import ReturnPolicyError
    state=json.loads(state_path.read_text())
    issuing,requesting=state["company"],"CI Synthetic Beta"
    maker,checker="ci-billing-maker@example.invalid","ci-billing-checker@example.invalid"
    batch_dt="Intercompany Material Billing Batch"
    name=frappe.db.get_value(batch_dt,{"issuing_company":issuing,"requesting_company":requesting},"name")
    batch=frappe.get_doc(batch_dt,name)
    assert batch.status=="Invoiced" and batch.approved_by==checker and batch.total_amount==250
    frappe.reload_doc("ccpc_erp","doctype","ccpc_billing_correction_request",force=True)
    frappe.db.commit()
    frappe.clear_cache()
    assert frappe.db.count(REQUEST)==0
    assert not frappe.get_meta(REQUEST).permissions
    keys=("ccpc_intercompany_batch_review_pairs","ccpc_intercompany_invoice_draft_review_pairs",
          "ccpc_intercompany_correction_review_pairs","ccpc_intercompany_recharge_review_item")
    assert not any(frappe.conf.get(key) for key in keys)
    def full():
        data=snapshot()
        for dt in (batch_dt,"Intercompany Material Billing Item","CCPC Material Return","CCPC Material Return Reversal",
                   "Sales Invoice","Sales Invoice Item","Purchase Invoice","Purchase Invoice Item","Payment Ledger Entry",REQUEST):
            data[dt]=frappe.get_all(dt,fields=["*"],order_by="name")
        return normalize(data)
    before=full()
    frappe.db.rollback()
    req_id="ci-full-correction-001"
    reason="Synthetic duplicate charge review"
    request=lambda:request_billing_correction(name,req_id,reason)
    approve=lambda:approve_billing_correction(req_id)
    rejected=0
    def denied(op,actor,kind,reason,baseline,mutate=None):
        nonlocal rejected
        try:
            if mutate:
                mutate()
            frappe.set_user(actor)
            try:
                op()
            except kind as exc:
                assert reason.lower() in str(exc).lower(),(reason,str(exc))
                rejected+=1
            else:
                raise AssertionError("Invalid correction transition accepted")
        finally:
            frappe.db.rollback()
            frappe.set_user("Administrator")
            frappe.db.rollback()
        assert full()==baseline
        frappe.db.rollback()
    for key in keys[:2]:
        frappe.conf[key]=[[issuing,requesting]]
    frappe.conf[keys[3]]="CI-MATERIAL-RECHARGE"
    try:
        denied(request,maker,frappe.PermissionError,"correction review is disabled",before)
        frappe.conf[keys[2]]=[[issuing,requesting]]
        denied(request,checker,frappe.PermissionError,"required explicit role",before)
        denied(request,"Administrator",frappe.PermissionError,"named billing actor",before)
        denied(lambda:request_billing_correction(name,"bad","short"),maker,ReturnPolicyError,"identifier",before)
        denied(lambda:request_billing_correction(name,req_id,"short"),maker,ReturnPolicyError,"reason",before)
        frappe.set_user(maker)
        try:
            assert billing_interface_call(issuing,requesting,"request_correction",name=name,request_id=req_id,reason=reason)==dict(name=req_id)
            assert frappe.db.count(REQUEST)==1
            frappe.db.rollback()
        finally:
            frappe.set_user("Administrator")
            frappe.db.rollback()
        assert full()==before
        frappe.db.rollback()
        from ccpcerp.ccpc_erp.doctype.ccpc_billing_correction_request.ccpc_billing_correction_request import CCPCBillingCorrectionRequest
        def injected(doc):
            assert frappe.db.count(REQUEST,{"billing_batch":name})==1
            raise RuntimeError("injected correction after insert failure")
        frappe.set_user(maker)
        try:
            with patch.object(CCPCBillingCorrectionRequest,"after_insert",injected,create=True):
                try:
                    request()
                except RuntimeError as exc:
                    assert str(exc)=="injected correction after insert failure"
                else:
                    raise AssertionError("Expected correction insert failure")
            frappe.db.commit()
        finally:
            frappe.db.rollback()
            frappe.set_user("Administrator")
            frappe.db.rollback()
        assert full()==before
        frappe.db.rollback()
        print("CCPC_CORRECTION_REQUEST_CAUGHT_FAILURE_ROLLBACK_PASS",flush=True)
        day=getdate(batch.period_end)
        clock=datetime.combine(day+timedelta(days=1),datetime.min.time()).replace(hour=13)
        frappe.set_user(maker)
        try:
            assert billing_interface_call(issuing,requesting,"request_correction",name=name,request_id=req_id,reason=reason)==dict(name=req_id)
            commit_correction_race("REQUEST","ci-billing-both@example.invalid",issuing,requesting,name,req_id,clock,day)
        finally:
            frappe.db.rollback()
            frappe.set_user("Administrator")
            frappe.db.rollback()
        requested=full()
        assert all(requested[dt]==before[dt] for dt in before if dt!=REQUEST)
        doc=frappe.get_doc(REQUEST,req_id)
        assert doc.owner==doc.requested_by==maker and doc.status=="Requested" and doc.amount_cents==25000
        assert len(doc.request_digest)==64 and not doc.approval_digest
        assert doc.billing_batch==name and doc.sales_invoice==batch.sales_invoice and doc.purchase_invoice==batch.purchase_invoice
        frappe.db.rollback()
        denied(request,maker,ReturnPolicyError,"already exists",requested)
        denied(lambda:request_billing_correction(name,"ci-full-correction-002",reason),maker,ReturnPolicyError,"already exists",requested)
        def edit():
            doc=frappe.get_doc(REQUEST,req_id)
            doc.reason="Unapproved change"
            doc.save(ignore_permissions=True)
        denied(edit,"Administrator",frappe.PermissionError,"controlled by the correction service",requested)
        denied(lambda:frappe.delete_doc(REQUEST,req_id,ignore_permissions=True),"Administrator",frappe.PermissionError,"cannot be deleted",requested)
        def direct():
            doc=frappe.get_doc(REQUEST,req_id)
            clone=frappe.copy_doc(doc)
            for field in frappe.get_meta(REQUEST).fields:
                clone.set(field.fieldname,doc.get(field.fieldname))
            clone.request_id="ci-direct-correction"
            clone.insert(ignore_permissions=True)
        denied(direct,"Administrator",frappe.PermissionError,"controlled by the correction service",requested)
        # Physical unique indexes must reject even direct uncommitted insertion.
        clone=frappe.get_doc(doc.as_dict())
        clone.name="ci-duplicate-correction"
        clone.request_id="ci-duplicate-correction"
        try:
            clone.db_insert()
        except (frappe.DuplicateEntryError,frappe.UniqueValidationError):
            pass
        else:
            raise AssertionError("Duplicate correction claim accepted")
        finally:
            frappe.db.rollback()
        assert full()==requested
        frappe.db.rollback()
        after_close=datetime.combine(getdate(batch.period_end)+timedelta(days=1),datetime.min.time()).replace(hour=13)
        with patch.object(drafts,"now_datetime",return_value=after_close):
            denied(approve,maker,frappe.PermissionError,"required explicit role",requested)
            denied(approve,checker,ReturnPolicyError,"fingerprint mismatch",requested,
                lambda:frappe.db.set_value(REQUEST,req_id,"reason","Changed correction reason",update_modified=False))
            denied(approve,checker,ReturnPolicyError,"no longer matches",requested,
                lambda:frappe.db.set_value(REQUEST,req_id,"amount_cents",24900,update_modified=False))
            denied(approve,checker,frappe.PermissionError,"two different named users",requested,
                lambda:frappe.db.set_value(REQUEST,req_id,"requested_by",checker,update_modified=False))
            denied(approve,checker,ReturnPolicyError,"completely unpaid",requested,
                lambda:frappe.db.set_value("Sales Invoice",batch.sales_invoice,"outstanding_amount",125,update_modified=False))
            frappe.set_user(checker)
            try:
                assert len(approve())==64
                assert frappe.db.get_value(REQUEST,req_id,"status")=="Approved"
                frappe.db.rollback()
            finally:
                frappe.set_user("Administrator")
                frappe.db.rollback()
            assert full()==requested
            frappe.db.rollback()
            frappe.set_user(checker)
            try:
                assert billing_interface_call(issuing,requesting,"approve_correction",name=req_id)==dict(name=req_id,status="Approved")
                digest=frappe.db.get_value(REQUEST,req_id,"approval_digest")
                commit_correction_race("APPROVAL","ci-billing-both@example.invalid",issuing,requesting,name,req_id,after_close,day)
            finally:
                frappe.db.rollback()
                frappe.set_user("Administrator")
                frappe.db.rollback()
            approved=full()
            assert all(approved[dt]==requested[dt] for dt in requested if dt!=REQUEST)
            doc=frappe.get_doc(REQUEST,req_id)
            assert doc.status=="Approved" and doc.approved_by==checker and doc.approval_digest==digest
            assert doc.requested_by==maker and doc.approved_at>=doc.requested_at
            assert len(digest)==64 and doc.request_digest==requested[REQUEST][0]["request_digest"]
            changed={key for key in requested[REQUEST][0] if requested[REQUEST][0][key]!=approved[REQUEST][0][key]}
            assert changed.issubset({"status","approved_by","approved_at","approval_digest","modified","modified_by"})
            frappe.db.rollback()
            denied(approve,checker,ReturnPolicyError,"unapproved correction request",approved)
            denied(edit,"Administrator",frappe.PermissionError,"controlled by the correction service",approved)
        assert rejected==17,rejected
        print("CCPC_BILLING_CORRECTION_APPROVAL_PASS: one durable PHP250 correction request, independent approval, 17 negative cases, rollback and unique claim, unchanged financial records",flush=True)
    finally:
        frappe.db.rollback()
        frappe.set_user("Administrator")
        for key in keys:
            frappe.conf.pop(key,None)
        frappe.db.rollback()



def correction_drafts(state_path):
    from frappe.permissions import add_permission
    from datetime import datetime,timedelta
    from unittest.mock import patch
    from frappe.utils import getdate
    from ccpcerp.ccpc_erp import intercompany_invoice_drafts as invoices
    from ccpcerp.ccpc_erp import intercompany_correction_drafts as corrections
    from ccpcerp.ccpc_erp.linked_return_policy import ReturnPolicyError
    state=json.loads(state_path.read_text())
    issuing,requesting=state["company"],"CI Synthetic Beta"
    checker="ci-billing-checker@example.invalid"
    request="ci-full-correction-001"
    dt="CCPC Billing Correction Request"
    doc=frappe.get_doc(dt,request)
    assert doc.status=="Approved" and not doc.credit_note and not doc.debit_note
    batch=frappe.get_doc("Intercompany Material Billing Batch",doc.billing_batch)
    day=getdate(batch.period_end)
    # Reproduce the private Finance Controller permissions exactly: no
    # ordinary invoice rights. The reviewed service must authorize only its
    # locked approved pair, not grant or bypass ordinary Desk operations.
    from erpnext.controllers.sales_and_purchase_return import make_return_doc
    def rights_snapshot():
        return {table:frappe.get_all(table,filters={"parent":["in",["Sales Invoice","Purchase Invoice"]]},
                    fields=["*"],order_by="name") for table in ("DocPerm","Custom DocPerm")}
    permission_before=rights_snapshot()
    def ordinary_invoice_denials():
        frappe.set_user(checker)
        try:
            for dt,name in (("Sales Invoice",batch.sales_invoice),("Purchase Invoice",batch.purchase_invoice)):
                source=frappe.get_doc(dt,name)
                for doc,ptype in ((source,"read"),(frappe.new_doc(dt),"create"),
                                  (source,"write"),(source,"submit")):
                    try:
                        doc.check_permission(ptype)
                    except frappe.PermissionError:
                        pass
                    else:
                        raise AssertionError("Ordinary invoice permission unexpectedly allowed: "+dt+" "+ptype)
                try:
                    make_return_doc(dt,name)
                except frappe.PermissionError:
                    pass
                else:
                    raise AssertionError("Ordinary return mapper unexpectedly allowed")
        finally:
            frappe.db.rollback()
            frappe.set_user("Administrator")
            frappe.db.rollback()
        assert rights_snapshot()==permission_before
        frappe.db.rollback()
    ordinary_invoice_denials()
    print("CCPC_SCOPED_CORRECTION_NATIVE_PERMISSION_DENIAL_PASS: both invoice types read/create/write/submit and ordinary return mapper denied",flush=True)
    def full():
        data=snapshot()
        for table in (dt,"Intercompany Material Billing Batch","Intercompany Material Billing Item",
                      "Sales Invoice","Sales Invoice Item","Purchase Invoice","Purchase Invoice Item",
                      "Payment Ledger Entry","Sales Taxes and Charges","Purchase Taxes and Charges"):
            data[table]=frappe.get_all(table,fields=["*"],order_by="name")
        return normalize(data)
    before=full()
    frappe.db.rollback()
    keys=("ccpc_intercompany_batch_review_pairs","ccpc_intercompany_invoice_draft_review_pairs",
          "ccpc_intercompany_correction_review_pairs","ccpc_intercompany_correction_draft_review_pairs",
          "ccpc_intercompany_recharge_review_item")
    assert not any(frappe.conf.get(key) for key in keys)
    for key in keys[:3]:
        frappe.conf[key]=[[issuing,requesting]]
    frappe.conf[keys[4]]="CI-MATERIAL-RECHARGE"
    create=lambda:corrections.create_correction_drafts(request,day)
    def denied(op,actor,kind,reason,baseline,mutate=None):
        try:
            if mutate:
                mutate()
            frappe.set_user(actor)
            try:
                op()
            except kind as exc:
                assert reason.lower() in str(exc).lower(),(reason,str(exc))
            else:
                raise AssertionError("Invalid correction draft operation accepted")
        finally:
            frappe.db.rollback()
            frappe.set_user("Administrator")
            frappe.db.rollback()
        assert full()==baseline
        frappe.db.rollback()
    clock=datetime.combine(day+timedelta(days=1),datetime.min.time()).replace(hour=13)
    try:
        with patch.object(invoices,"now_datetime",return_value=clock), patch.object(corrections,"nowdate",return_value=str(day)):
            denied(create,checker,frappe.PermissionError,"draft review is disabled",before)
            frappe.conf[keys[3]]=[[issuing,requesting]]
            denied(create,"ci-billing-maker@example.invalid",frappe.PermissionError,"required explicit role",before)
            denied(create,checker,ReturnPolicyError,"fingerprint mismatch",before,
                lambda:frappe.db.set_value(dt,request,"approval_digest","0"*64,update_modified=False))
            denied(lambda:corrections.create_correction_drafts(request,day-timedelta(days=1)),
                checker,ReturnPolicyError,"Correction date",before)
            original_insert=corrections._insert_note
            def injected(original,total,date):
                if original.doctype=="Purchase Invoice":
                    assert frappe.db.count("Sales Invoice",{"return_against":batch.sales_invoice})==1
                    raise RuntimeError("injected second note failure")
                return original_insert(original,total,date)
            frappe.set_user(checker)
            try:
                with patch.object(corrections,"_insert_note",side_effect=injected):
                    try:
                        create()
                    except RuntimeError as exc:
                        assert str(exc)=="injected second note failure"
                    else:
                        raise AssertionError("Expected second note failure")
                frappe.db.commit()
            finally:
                frappe.db.rollback()
                frappe.set_user("Administrator")
                frappe.db.rollback()
            assert full()==before
            frappe.db.rollback()
            frappe.set_user(checker)
            try:
                result=billing_interface_call(issuing,requesting,"create_correction_drafts",name=request,posting_date=str(day))
                frappe.db.commit()
            finally:
                frappe.db.rollback()
                frappe.set_user("Administrator")
                frappe.db.rollback()
            after=full()
            doc.reload()
            assert doc.status=="Drafted" and doc.credit_note==result["credit_note"] and doc.debit_note==result["debit_note"]
            for table in before:
                if table not in (dt,"Sales Invoice","Sales Invoice Item","Purchase Invoice","Purchase Invoice Item"):
                    assert after[table]==before[table],table
            for table in ("Sales Invoice","Sales Invoice Item","Purchase Invoice","Purchase Invoice Item"):
                current={row["name"]:row for row in after[table]}
                assert all(current.get(row["name"])==row for row in before[table]),table
            for invoice,original,note_name in (("Sales Invoice",batch.sales_invoice,doc.credit_note),
                                               ("Purchase Invoice",batch.purchase_invoice,doc.debit_note)):
                note=frappe.get_doc(invoice,note_name)
                assert note.docstatus==0 and note.is_return and note.return_against==original
                assert note.grand_total==-250 and not note.update_stock
                assert frappe.db.get_value(invoice,original,"outstanding_amount")==250
            frappe.db.rollback()
            denied(create,checker,ReturnPolicyError,"Prior credit or debit note history",after)
            for invoice,note_name in (("Sales Invoice",doc.credit_note),("Purchase Invoice",doc.debit_note)):
                def edit():
                    note=frappe.get_doc(invoice,note_name)
                    note.return_against=None
                    note.save(ignore_permissions=True)
                denied(edit,"Administrator",frappe.PermissionError,"correction note is protected",after)
                def submit():
                    note=frappe.get_doc(invoice,note_name)
                    note.flags.ignore_permissions=True
                    note.submit()
                denied(submit,"Administrator",frappe.PermissionError,"correction note is protected",after)
        ordinary_invoice_denials()
        assert rights_snapshot()==permission_before
        print("CCPC_SCOPED_CORRECTION_PERMISSIONS_UNCHANGED_PASS: controlled pair succeeded; ordinary permissions and mapper remain denied",flush=True)
        print("CCPC_PAIRED_CORRECTION_DRAFTS_PASS: native PHP minus250 credit and debit drafts, original outstanding unchanged, second insert rollback and direct mutation blocked",flush=True)
    finally:
        frappe.db.rollback()
        frappe.set_user("Administrator")
        for key in keys:
            frappe.conf.pop(key,None)
        frappe.db.rollback()



def start_native_payment_race(invoice_type,original,payment):
    """The correction winner has posted both notes but has not committed."""
    import subprocess,select,time
    code="import sys,frappe\nsite,db,invoice_type,original,payment=sys.argv[1:]\nassert site==\"ci-upgrade.localhost\" and db==\"ci_ccpc_cross_run_upgrade\"\nassert invoice_type in (\"Sales Invoice\",\"Purchase Invoice\")\nfrappe.init(site,sites_path=\".\")\nfrappe.connect()\ntry:\n    assert frappe.db.sql(\"SELECT DATABASE()\")[0][0]==db\n    assert frappe.conf.pause_scheduler and frappe.conf.disable_scheduler\n    frappe.set_user(\"Administrator\")\n    assert frappe.db.get_value(invoice_type,original,\"outstanding_amount\")==250\n    pe=frappe.get_doc(\"Payment Entry\",payment)\n    assert pe.docstatus==0 and len(pe.references)==1\n    assert pe.references[0].reference_name==original and pe.references[0].allocated_amount==125\n    print(\"CCPC_PAYMENT_RACE_READY:\"+str(frappe.db.sql(\"SELECT CONNECTION_ID()\")[0][0]),flush=True)\n    try:\n        pe.submit()\n    except frappe.QueryDeadlockError as exc:\n        cause=exc.__cause__\n        code=cause.args[0] if cause and cause.args and isinstance(cause.args[0],int) else 0\n        table=next((label for raw,label in ((\"tabSales Invoice\",\"sales\"),(\"tabPurchase Invoice\",\"purchase\")) if cause and raw in str(cause)),\"other\")\n        print(\"CCPC_PAYMENT_RACE_CONFLICT:\"+str(code)+\":\"+table,flush=True)\n        assert code==1213 or (code==1020 and table in (\"sales\",\"purchase\"))\n        frappe.db.rollback()\n    except frappe.ValidationError as exc:\n        assert \"Protected billing payment exceeds current outstanding\" in str(exc)\n        frappe.db.rollback()\n        print(\"CCPC_PAYMENT_RACE_POLICY_DENIED\",flush=True)\n    else:\n        frappe.db.rollback()\n        raise AssertionError(\"Concurrent payment accepted after correction\")\n    assert frappe.db.get_value(invoice_type,original,\"outstanding_amount\")==0\n    assert frappe.db.get_value(\"Payment Entry\",payment,\"docstatus\")==0\n    assert not frappe.db.count(\"GL Entry\",{\"voucher_type\":\"Payment Entry\",\"voucher_no\":payment})\n    assert not frappe.db.count(\"Payment Ledger Entry\",{\"voucher_type\":\"Payment Entry\",\"voucher_no\":payment})\n    frappe.db.rollback()\n    try:\n        frappe.get_doc(\"Payment Entry\",payment).submit()\n    except frappe.ValidationError as exc:\n        assert \"Protected billing payment exceeds current outstanding\" in str(exc)\n        frappe.db.rollback()\n    else:\n        frappe.db.rollback()\n        raise AssertionError(\"Fresh payment retry accepted\")\n    print(\"CCPC_PAYMENT_RACE_LOSER_AND_RETRY_REJECTED\",flush=True)\nfinally:\n    frappe.destroy()\n"
    peer=subprocess.Popen([sys.executable,"-B","-c",code,SITE,DB,invoice_type,original,payment],
        stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
    try:
        connection=None
        deadline=time.monotonic()+30
        while time.monotonic()<deadline:
            if not select.select([peer.stdout],[],[],1)[0]:
                continue
            line=peer.stdout.readline()
            if line.startswith("CCPC_PAYMENT_RACE_READY:"):
                connection=int(line.split(":",1)[1])
                break
            if not line:
                break
        assert connection and connection!=frappe.db.sql("SELECT CONNECTION_ID()")[0][0]
        deadline=time.monotonic()+20
        blocked=False
        while time.monotonic()<deadline:
            for process in frappe.db.sql("SHOW FULL PROCESSLIST",as_dict=True):
                query=process.get("Info") or ""
                if int(process.get("Id") or 0)==connection and ("tab"+invoice_type) in query and "FOR UPDATE" in query.upper() and "outstanding_amount" in query:
                    blocked=True
                    break
            if blocked:
                break
            assert peer.poll() is None,"Payment peer exited before invoice lock"
            time.sleep(0.1)
        assert blocked,"Native payment invoice row lock not observed"
        print("CCPC_NATIVE_PAYMENT_"+("SALES" if invoice_type=="Sales Invoice" else "PURCHASE")+"_RACE_LOCK_OBSERVED",flush=True)
        return peer
    except BaseException:
        if peer.poll() is None:
            peer.kill()
        peer.communicate()
        raise


def finish_native_payment_race(peer,invoice_type):
    import re
    output,errors=peer.communicate(timeout=45)
    for line in output.splitlines():
        if re.fullmatch(r"CCPC_PAYMENT_RACE_(?:CONFLICT:[0-9]+:(?:sales|purchase|other)|POLICY_DENIED|LOSER_AND_RETRY_REJECTED)",line):
            print(line,flush=True)
    if peer.returncode:
        print("CCPC_PAYMENT_RACE_CHILD_ERROR_CLASSES:"+str(re.findall(r"(?m)^([A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception)):",errors)[-4:]),flush=True)
        print("CCPC_PAYMENT_RACE_CHILD_FRAMES:"+str(re.findall(r'File "[^"]*?([A-Za-z0-9_.-]+\\.py|<string>)", line (\\d+), in ([A-Za-z0-9_<>]+)',errors)[-10:]),flush=True)
    assert peer.returncode==0 and "CCPC_PAYMENT_RACE_LOSER_AND_RETRY_REJECTED" in output.splitlines()
    print("CCPC_NATIVE_PAYMENT_"+("SALES" if invoice_type=="Sales Invoice" else "PURCHASE")+"_CONCURRENCY_PASS",flush=True)


def native_correction_journal(invoice,amount,cash,*,draft=False,unallocated=False):
    """Native balanced Journal Entry with exact invoice reference."""
    assert frappe.session.user=="Administrator"
    sales=invoice.doctype=="Sales Invoice"
    party_account=invoice.debit_to if sales else invoice.credit_to
    center=frappe.db.get_value("Company",invoice.company,"cost_center")
    assert center
    party_row=dict(account=party_account,party_type="Customer" if sales else "Supplier",
        party=invoice.customer if sales else invoice.supplier,reference_type=invoice.doctype,
        reference_name=invoice.name,cost_center=center,exchange_rate=1,
        debit_in_account_currency=0 if sales else amount,credit_in_account_currency=amount if sales else 0)
    cash_row=dict(account=cash,cost_center=center,exchange_rate=1,
        debit_in_account_currency=amount if sales else 0,credit_in_account_currency=0 if sales else amount)
    if unallocated:
        party_row.pop("reference_type")
        party_row.pop("reference_name")
    journal=frappe.get_doc(dict(doctype="Journal Entry",voucher_type="Journal Entry",
        company=invoice.company,posting_date=invoice.posting_date,accounts=[party_row,cash_row]))
    journal.insert()
    if draft:
        return journal.name
    journal.submit()
    assert journal.docstatus==1
    if unallocated:
        assert frappe.db.get_value(invoice.doctype,invoice.name,"outstanding_amount")==250
        return journal.name
    assert frappe.db.get_value(invoice.doctype,invoice.name,"outstanding_amount")==250-amount
    gl=frappe.get_all("GL Entry",filters={"voucher_type":"Journal Entry","voucher_no":journal.name},
        fields=["account","debit","credit","company","is_cancelled"])
    expected={cash:(amount,0),party_account:(0,amount)} if sales else {cash:(0,amount),party_account:(amount,0)}
    assert len(gl)==2 and all(row.company==invoice.company and not row.is_cancelled for row in gl)
    assert {row.account:(row.debit,row.credit) for row in gl}==expected
    ple=frappe.get_all("Payment Ledger Entry",filters={"voucher_type":"Journal Entry","voucher_no":journal.name},fields=["*"])
    assert len(ple)==1 and ple[0].account==party_account and ple[0].company==invoice.company
    assert ple[0].against_voucher_type==invoice.doctype and ple[0].against_voucher_no==invoice.name
    assert ple[0].amount==ple[0].amount_in_account_currency==-amount and not ple[0].delinked
    return journal.name


def start_native_journal_race(invoice_type,original,payment):
    """The correction winner has posted both notes but has not committed."""
    import subprocess,select,time
    code="import sys,frappe\nsite,db,invoice_type,original,payment=sys.argv[1:]\nassert site==\"ci-upgrade.localhost\" and db==\"ci_ccpc_cross_run_upgrade\"\nassert invoice_type in (\"Sales Invoice\",\"Purchase Invoice\")\nfrappe.init(site,sites_path=\".\")\nfrappe.connect()\ntry:\n    assert frappe.db.sql(\"SELECT DATABASE()\")[0][0]==db\n    assert frappe.conf.pause_scheduler and frappe.conf.disable_scheduler\n    frappe.set_user(\"Administrator\")\n    assert frappe.db.get_value(invoice_type,original,\"outstanding_amount\")==250\n    pe=frappe.get_doc(\"Journal Entry\",payment)\n    assert pe.docstatus==0 and len(pe.accounts)==2\n    row=next(row for row in pe.accounts if row.reference_name==original)\n    assert row.reference_type==invoice_type and (row.credit_in_account_currency if invoice_type==\"Sales Invoice\" else row.debit_in_account_currency)==125\n    print(\"CCPC_JOURNAL_RACE_READY:\"+str(frappe.db.sql(\"SELECT CONNECTION_ID()\")[0][0]),flush=True)\n    try:\n        pe.submit()\n    except frappe.QueryDeadlockError as exc:\n        cause=exc.__cause__\n        code=cause.args[0] if cause and cause.args and isinstance(cause.args[0],int) else 0\n        table=next((label for raw,label in ((\"tabSales Invoice\",\"sales\"),(\"tabPurchase Invoice\",\"purchase\")) if cause and raw in str(cause)),\"other\")\n        print(\"CCPC_JOURNAL_RACE_CONFLICT:\"+str(code)+\":\"+table,flush=True)\n        assert code==1213 or (code==1020 and table in (\"sales\",\"purchase\"))\n        frappe.db.rollback()\n    except frappe.ValidationError as exc:\n        assert \"Protected billing journal exceeds current outstanding\" in str(exc)\n        frappe.db.rollback()\n        print(\"CCPC_JOURNAL_RACE_POLICY_DENIED\",flush=True)\n    else:\n        frappe.db.rollback()\n        raise AssertionError(\"Concurrent payment accepted after correction\")\n    assert frappe.db.get_value(invoice_type,original,\"outstanding_amount\")==0\n    assert frappe.db.get_value(\"Journal Entry\",payment,\"docstatus\")==0\n    assert not frappe.db.count(\"GL Entry\",{\"voucher_type\":\"Journal Entry\",\"voucher_no\":payment})\n    assert not frappe.db.count(\"Payment Ledger Entry\",{\"voucher_type\":\"Journal Entry\",\"voucher_no\":payment})\n    frappe.db.rollback()\n    try:\n        frappe.get_doc(\"Journal Entry\",payment).submit()\n    except frappe.ValidationError as exc:\n        assert \"Protected billing journal exceeds current outstanding\" in str(exc)\n        frappe.db.rollback()\n    else:\n        frappe.db.rollback()\n        raise AssertionError(\"Fresh payment retry accepted\")\n    print(\"CCPC_JOURNAL_RACE_LOSER_AND_RETRY_REJECTED\",flush=True)\nfinally:\n    frappe.destroy()\n"
    peer=subprocess.Popen([sys.executable,"-B","-c",code,SITE,DB,invoice_type,original,payment],
        stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
    try:
        connection=None
        deadline=time.monotonic()+30
        while time.monotonic()<deadline:
            if not select.select([peer.stdout],[],[],1)[0]:
                continue
            line=peer.stdout.readline()
            if line.startswith("CCPC_JOURNAL_RACE_READY:"):
                connection=int(line.split(":",1)[1])
                break
            if not line:
                break
        assert connection and connection!=frappe.db.sql("SELECT CONNECTION_ID()")[0][0]
        deadline=time.monotonic()+20
        blocked=False
        while time.monotonic()<deadline:
            for process in frappe.db.sql("SHOW FULL PROCESSLIST",as_dict=True):
                query=process.get("Info") or ""
                if int(process.get("Id") or 0)==connection and ("tab"+invoice_type) in query and "FOR UPDATE" in query.upper() and "outstanding_amount" in query:
                    blocked=True
                    break
            if blocked:
                break
            assert peer.poll() is None,"Journal peer exited before invoice lock"
            time.sleep(0.1)
        assert blocked,"Native journal invoice row lock not observed"
        print("CCPC_NATIVE_JOURNAL_"+("SALES" if invoice_type=="Sales Invoice" else "PURCHASE")+"_RACE_LOCK_OBSERVED",flush=True)
        return peer
    except BaseException:
        if peer.poll() is None:
            peer.kill()
        peer.communicate()
        raise


def finish_native_journal_race(peer,invoice_type):
    import re
    output,errors=peer.communicate(timeout=45)
    for line in output.splitlines():
        if re.fullmatch(r"CCPC_JOURNAL_RACE_(?:CONFLICT:[0-9]+:(?:sales|purchase|other)|POLICY_DENIED|LOSER_AND_RETRY_REJECTED)",line):
            print(line,flush=True)
    if peer.returncode:
        print("CCPC_JOURNAL_RACE_CHILD_ERROR_CLASSES:"+str(re.findall(r"(?m)^([A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception)):",errors)[-4:]),flush=True)
        print("CCPC_JOURNAL_RACE_CHILD_FRAMES:"+str(re.findall(r'File "[^"]*?([A-Za-z0-9_.-]+\\.py|<string>)", line (\\d+), in ([A-Za-z0-9_<>]+)',errors)[-10:]),flush=True)
    assert peer.returncode==0 and "CCPC_JOURNAL_RACE_LOSER_AND_RETRY_REJECTED" in output.splitlines()
    print("CCPC_NATIVE_JOURNAL_"+("SALES" if invoice_type=="Sales Invoice" else "PURCHASE")+"_CONCURRENCY_PASS",flush=True)


def native_reconciliation_rehearsal(invoice,cash,kind):
    """Real submitted advance, native reconciliation fetch/allocation/execute."""
    from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry
    from frappe.utils import getdate
    assert frappe.session.user=="Administrator"
    sales=invoice.doctype=="Sales Invoice"
    day=getdate(invoice.posting_date)
    if kind=="Payment Entry":
        pe=get_payment_entry(invoice.doctype,invoice.name,party_amount=125,bank_account=cash,
                             reference_date=day)
        pe.posting_date=day
        pe.reference_no="CI-UNALLOCATED-RECONCILE"
        pe.reference_date=day
        pe.set("references",[])
        pe.insert()
        pe.submit()
        assert pe.docstatus==1 and pe.unallocated_amount==125
        payment=pe.name
    else:
        assert kind=="Journal Entry"
        payment=native_correction_journal(invoice,125,cash,unallocated=True)
    assert frappe.db.get_value(invoice.doctype,invoice.name,"outstanding_amount")==250
    account=invoice.debit_to if sales else invoice.credit_to
    recon=frappe.get_doc(dict(doctype="Payment Reconciliation",company=invoice.company,
        party_type="Customer" if sales else "Supplier",party=invoice.customer if sales else invoice.supplier,
        receivable_payable_account=account,payment_name=payment,invoice_name=invoice.name,
        payment_limit=50,invoice_limit=50))
    recon.get_unreconciled_entries()
    pay=next(row for row in recon.payments if row.reference_type==kind and row.reference_name==payment)
    inv=next(row for row in recon.invoices if row.invoice_type==invoice.doctype and row.invoice_number==invoice.name)
    assert pay.amount==125 and inv.outstanding_amount==250
    recon.allocate_entries(dict(payments=[pay.as_dict()],invoices=[inv.as_dict()]))
    assert len(recon.allocation)==1 and recon.allocation[0].allocated_amount==125
    try:
        recon.reconcile()
    except frappe.ValidationError as exc:
        assert "Reconciliation or allocation rewrite of a protected billing invoice" in str(exc)
    else:
        raise AssertionError("Native reconciliation bypassed protected allocation guard")
    finally:
        frappe.flags.ignore_party_validation=False
    assert frappe.db.get_value(invoice.doctype,invoice.name,"outstanding_amount")==250
    assert not frappe.db.count("Payment Ledger Entry",{"voucher_type":kind,"voucher_no":payment,
        "against_voucher_type":invoice.doctype,"against_voucher_no":invoice.name})


def native_unreconciliation_rehearsal(invoice,cash,kind):
    """Real native allocation and native Unreconcile Payment document."""
    payment=(native_correction_payment(invoice,125,cash) if kind=="Payment Entry"
             else native_correction_journal(invoice,125,cash))
    doc=frappe.get_doc(dict(doctype="Unreconcile Payment",company=invoice.company,
        voucher_type=kind,voucher_no=payment))
    doc.add_references()
    assert any(row.reference_doctype==invoice.doctype and row.reference_name==invoice.name
               and row.allocated_amount==125 for row in doc.allocations)
    doc.insert()
    try:
        doc.submit()
    except frappe.ValidationError as exc:
        assert "Reconciliation or allocation rewrite of a protected billing invoice" in str(exc)
    else:
        raise AssertionError("Native unreconciliation bypassed protected allocation guard")
    assert frappe.db.get_value(invoice.doctype,invoice.name,"outstanding_amount")==125
    assert frappe.db.get_value("Unreconcile Payment",doc.name,"docstatus")==0
    assert frappe.db.count("Payment Ledger Entry",{"voucher_type":kind,"voucher_no":payment,
        "against_voucher_type":invoice.doctype,"against_voucher_no":invoice.name,"delinked":0})==1


def native_repost_rehearsal(company,day,dt,name,*,worker=False):
    """Exercise native request validation; legacy accounting worker rechecks."""
    from unittest.mock import patch
    from erpnext.accounts.doctype.repost_accounting_ledger import repost_accounting_ledger as native
    from ccpcerp.ccpc_erp import intercompany_repost_guard as guard
    reason="Ledger repost of protected intercompany billing evidence requires separate review"
    voucher=dict(voucher_type=dt,voucher_no=name)
    for kind in ("Repost Accounting Ledger","Repost Payment Ledger"):
        if kind=="Repost Accounting Ledger":
            doc=frappe.get_doc(dict(doctype=kind,company=company,vouchers=[voucher.copy()]))
        else:
            doc=frappe.get_doc(dict(doctype=kind,company=company,posting_date=day,
                                    add_manually=1,repost_vouchers=[voucher.copy()]))
        try:
            doc.insert()
        except frappe.ValidationError as exc:
            assert reason in str(exc)
        else:
            raise AssertionError("Native protected repost request accepted")
    if worker:
        # Model a document queued BEFORE the new guard was installed. No actual
        # ledger operation is bypassed: only construct the historical request.
        with patch.object(guard,"_guard_vouchers",return_value=None):
            legacy=frappe.get_doc(dict(doctype="Repost Accounting Ledger",company=company,
                vouchers=[voucher.copy()])).insert()
        frappe.db.set_value(legacy.doctype,legacy.name,{"docstatus":1,"status":"Queued"})
        frappe.db.set_value("Repost Accounting Ledger Items",legacy.vouchers[0].name,"docstatus",1)
        before={table:frappe.get_all(table,fields=["*"],order_by="name") for table in
                ("GL Entry","Payment Ledger Entry","Advance Payment Ledger Entry")}
        try:
            native.repost(legacy.name,commit=False)
        except frappe.ValidationError as exc:
            assert reason in str(exc)
        else:
            raise AssertionError("Legacy accounting repost worker bypassed protected precondition")
        finally:
            frappe.flags.through_repost_accounting_ledger=False
        assert frappe.db.get_value(legacy.doctype,legacy.name,"status")=="Failed"
        assert all(frappe.get_all(table,fields=["*"],order_by="name")==rows for table,rows in before.items())
        # A legacy native Payment Ledger job can already exist before the guard.
        # Use actual Frappe execute_job dispatch, not a mocked worker or ledger.
        from frappe.utils.background_jobs import execute_job
        native_method=guard._PAYMENT_REPOST_METHOD
        with patch.object(guard,"_guard_vouchers",return_value=None):
            legacy_payment=frappe.get_doc(dict(doctype="Repost Payment Ledger",company=company,
                posting_date=day,add_manually=1,repost_vouchers=[voucher.copy()])).insert()
        frappe.db.set_value(legacy_payment.doctype,legacy_payment.name,{"docstatus":1,"repost_status":"Queued"})
        frappe.db.set_value("Repost Payment Ledger Items",legacy_payment.repost_vouchers[0].name,"docstatus",1)
        assert "ccpcerp.ccpc_erp.intercompany_repost_guard.protect_repost_background_job" in frappe.get_hooks("before_job")
        try:
            execute_job(site=SITE,method=native_method,event=None,job_name="ci-legacy-payment-repost",
                        kwargs={"docname":legacy_payment.name},user="Administrator",is_async=False)
        except frappe.ValidationError as exc:
            assert reason in str(exc)
        else:
            raise AssertionError("Legacy payment repost dispatch bypassed protection")
        assert frappe.db.get_value(legacy_payment.doctype,legacy_payment.name,"repost_status")=="Queued"
        assert all(frappe.get_all(table,fields=["*"],order_by="name")==rows for table,rows in before.items())
        endpoint=frappe.override_whitelisted_method(native_method)
        assert endpoint=="ccpcerp.ccpc_erp.intercompany_repost_guard.start_payment_ledger_repost"
        try:
            frappe.call(endpoint,docname=legacy_payment.name)
        except frappe.ValidationError as exc:
            assert reason in str(exc)
        else:
            raise AssertionError("Direct payment repost endpoint bypassed protection")
        assert frappe.db.get_value(legacy_payment.doctype,legacy_payment.name,"repost_status")=="Queued"
        assert all(frappe.get_all(table,fields=["*"],order_by="name")==rows for table,rows in before.items())


def correction_posting(state_path):
    from datetime import datetime,timedelta
    from unittest.mock import patch
    from frappe.utils import getdate
    from ccpcerp.ccpc_erp import intercompany_invoice_drafts as invoices
    from ccpcerp.ccpc_erp import intercompany_correction_posting as posting
    from ccpcerp.ccpc_erp.linked_return_policy import ReturnPolicyError
    state=json.loads(state_path.read_text())
    issuing,requesting=state["company"],"CI Synthetic Beta"
    checker="ci-billing-checker@example.invalid"
    request="ci-full-correction-001"
    dt="CCPC Billing Correction Request"
    doc=frappe.get_doc(dt,request)
    assert doc.status=="Drafted" and doc.credit_note and doc.debit_note
    batch=frappe.get_doc("Intercompany Material Billing Batch",doc.billing_batch)
    day=getdate(batch.period_end)
    links=(("Sales Invoice",doc.sales_invoice,doc.credit_note),("Purchase Invoice",doc.purchase_invoice,doc.debit_note))
    cash=native_correction_cash_accounts((issuing,requesting))
    # Native setup wizard Party Type presets are required by Journal Entry
    # validate_party. This disposable restored site was not wizard-initialized.
    from erpnext.setup.setup_wizard.operations.install_fixtures import get_preset_records
    expected_party_types={"Customer":"Receivable","Supplier":"Payable"}
    party_presets={row["party_type"]:row for row in get_preset_records("Philippines")
                   if row.get("doctype")=="Party Type" and row.get("party_type") in expected_party_types}
    assert set(party_presets)==set(expected_party_types)
    for party_type,account_type in expected_party_types.items():
        assert party_presets[party_type]["account_type"]==account_type
        existing=frappe.db.get_value("Party Type",party_type,"name")
        if not existing:
            frappe.get_doc(party_presets[party_type]).insert()
            print("CCPC_JOURNAL_PARTY_TYPE_PRESET_CREATED:"+party_type,flush=True)
        else:
            print("CCPC_JOURNAL_PARTY_TYPE_PRESET_EXISTING:"+party_type,flush=True)
        assert frappe.db.get_value("Party Type",party_type,"account_type")==account_type
    frappe.db.commit()
    frappe.clear_cache()
    print("CCPC_JOURNAL_NATIVE_PARTY_TYPES_PASS",flush=True)
    settings=frappe.get_single("Accounts Settings")
    for kind in ("Sales Invoice","Purchase Invoice","Payment Entry","Journal Entry"):
        if not any(row.document_type==kind for row in settings.repost_allowed_types):
            settings.append("repost_allowed_types",dict(document_type=kind))
    settings.save()
    frappe.db.commit()
    from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry
    payment_drafts=[]
    journal_drafts=[]
    for invoice_type,original_name,note_name in links:
        original=frappe.get_doc(invoice_type,original_name)
        pe=get_payment_entry(invoice_type,original_name,party_amount=125,bank_account=cash[original.company],
                             reference_date=day)
        pe.posting_date=day
        pe.reference_no="CI-CORRECTION-RACE"
        pe.reference_date=day
        pe.insert()
        assert pe.docstatus==0 and pe.references[0].allocated_amount==125
        payment_drafts.append((invoice_type,original_name,pe.name))
        journal_drafts.append((invoice_type,original_name,native_correction_journal(original,125,cash[original.company],draft=True)))
    frappe.db.commit()
    def full():
        data=snapshot()
        for table in (dt,"Intercompany Material Billing Batch","Intercompany Material Billing Item",
                      "Sales Invoice","Sales Invoice Item","Purchase Invoice","Purchase Invoice Item",
                      "Payment Ledger Entry","Sales Taxes and Charges","Purchase Taxes and Charges","Payment Entry","Payment Entry Reference","Journal Entry","Journal Entry Account","Unreconcile Payment","Unreconcile Payment Entries","Advance Payment Ledger Entry","Repost Accounting Ledger","Repost Accounting Ledger Items","Repost Payment Ledger","Repost Payment Ledger Items"):
            data[table]=frappe.get_all(table,fields=["*"],order_by="name")
        return normalize(data)
    before=full()
    frappe.db.rollback()
    billing_interface_context_rehearsal(issuing,requesting,batch)
    assert full()==before
    frappe.db.rollback()
    keys=("ccpc_intercompany_batch_review_pairs","ccpc_intercompany_invoice_draft_review_pairs",
          "ccpc_intercompany_correction_review_pairs","ccpc_intercompany_correction_draft_review_pairs",
          "ccpc_intercompany_correction_post_review_pairs","ccpc_intercompany_recharge_review_item")
    assert not any(frappe.conf.get(key) for key in keys)
    for key in keys[:4]:
        frappe.conf[key]=[[issuing,requesting]]
    frappe.conf[keys[5]]="CI-MATERIAL-RECHARGE"
    submit=lambda:posting.submit_correction_pair(request)
    def denied(op,actor,kind,reason,baseline,mutate=None):
        try:
            if mutate:
                mutate()
            frappe.set_user(actor)
            try:
                op()
            except kind as exc:
                assert reason.lower() in str(exc).lower(),(reason,str(exc))
            else:
                raise AssertionError("Invalid correction submission accepted")
        finally:
            frappe.db.rollback()
            frappe.set_user("Administrator")
            frappe.db.rollback()
        assert full()==baseline
        frappe.db.rollback()
    clock=datetime.combine(day+timedelta(days=1),datetime.min.time()).replace(hour=13)
    try:
        with patch.object(invoices,"now_datetime",return_value=clock), patch.object(posting,"nowdate",return_value=str(day)):
            denied(submit,checker,frappe.PermissionError,"posting review is disabled",before)
            frappe.conf[keys[4]]=[[issuing,requesting]]
            denied(submit,"ci-billing-maker@example.invalid",frappe.PermissionError,"required explicit role",before)
            denied(submit,checker,ReturnPolicyError,"fingerprint mismatch",before,
                lambda:frappe.db.set_value(dt,request,"approval_digest","0"*64,update_modified=False))
            denied(submit,checker,ReturnPolicyError,"completely unpaid",before,
                lambda:frappe.db.set_value("Sales Invoice",doc.sales_invoice,"outstanding_amount",125,update_modified=False))
            denied(submit,checker,ReturnPolicyError,"header mismatch",before,
                lambda:frappe.db.set_value("Sales Invoice",doc.credit_note,"update_stock",1,update_modified=False))
            for invoice_type,original_name,note_name in links:
                original=frappe.get_doc(invoice_type,original_name)
                try:
                    native_correction_payment(original,125,cash[original.company])
                    frappe.set_user(checker)
                    try:
                        submit()
                    except ReturnPolicyError as exc:
                        assert "completely unpaid" in str(exc)
                    else:
                        raise AssertionError("Correction posted against actually paid invoice")
                    assert frappe.db.get_value(invoice_type,note_name,"docstatus")==0
                finally:
                    frappe.db.rollback()
                    frappe.set_user("Administrator")
                    frappe.db.rollback()
                assert full()==before
                frappe.db.rollback()
            print("CCPC_NATIVE_PAYMENT_AFTER_DRAFT_PASS: actual payment on either original blocks correction posting; both notes and ledgers unchanged after rollback",flush=True)
            for invoice_type,original_name,note_name in links:
                original=frappe.get_doc(invoice_type,original_name)
                for amount in (125,250):
                    try:
                        native_correction_journal(original,amount,cash[original.company])
                        frappe.set_user(checker)
                        try:
                            submit()
                        except ReturnPolicyError as exc:
                            assert "completely unpaid" in str(exc)
                        else:
                            raise AssertionError("Correction accepted actual journal settlement")
                        assert frappe.db.get_value(invoice_type,note_name,"docstatus")==0
                    finally:
                        frappe.db.rollback()
                        frappe.set_user("Administrator")
                        frappe.db.rollback()
                    assert full()==before
                    frappe.db.rollback()
            print("CCPC_NATIVE_JOURNAL_AFTER_DRAFT_PASS: four actual partial/full journal allocations, exact GL/PLE, correction denied and rollback",flush=True)
            for invoice_type,original_name,note_name in links:
                for kind in ("Payment Entry","Journal Entry"):
                    for rehearsal in (native_reconciliation_rehearsal,native_unreconciliation_rehearsal):
                        try:
                            original=frappe.get_doc(invoice_type,original_name)
                            rehearsal(original,cash[original.company],kind)
                        finally:
                            frappe.db.rollback()
                            frappe.set_user("Administrator")
                            frappe.db.rollback()
                        assert full()==before
                        frappe.db.rollback()
            print("CCPC_NATIVE_RECONCILIATION_GUARD_PASS: four native reconciliation and four unreconciliation attempts rejected; all protected records preserved",flush=True)
            for invoice_type,original_name,note_name in links:
                original=frappe.get_doc(invoice_type,original_name)
                try:
                    native_repost_rehearsal(original.company,day,invoice_type,original_name,worker=True)
                finally:
                    frappe.db.rollback()
                assert full()==before
                frappe.db.rollback()
                for kind in ("Payment Entry","Journal Entry"):
                    try:
                        payment=(native_correction_payment(original,125,cash[original.company]) if kind=="Payment Entry"
                                 else native_correction_journal(original,125,cash[original.company]))
                        native_repost_rehearsal(original.company,day,kind,payment,worker=True)
                    finally:
                        frappe.db.rollback()
                    assert full()==before
                    frappe.db.rollback()
            print("CCPC_NATIVE_REPOST_ORIGINALS_PASS: original invoices and linked payment/journal native requests and accounting worker rejected",flush=True)
            print("CCPC_LEGACY_PAYMENT_REPOST_ORIGINALS_PASS: six legacy jobs and direct endpoint calls denied without changing ledgers",flush=True)
            original_submit=posting._submit
            def injected(note,req):
                if note.doctype=="Purchase Invoice":
                    assert frappe.db.get_value("Sales Invoice",doc.credit_note,"docstatus")==1
                    assert frappe.db.count("GL Entry",{"voucher_type":"Sales Invoice","voucher_no":doc.credit_note})>0
                    assert frappe.db.get_value("Sales Invoice",doc.sales_invoice,"outstanding_amount")==0
                    raise RuntimeError("injected second correction submission failure")
                return original_submit(note,req)
            frappe.set_user(checker)
            try:
                with patch.object(posting,"_submit",side_effect=injected):
                    try:
                        submit()
                    except RuntimeError as exc:
                        assert str(exc)=="injected second correction submission failure"
                    else:
                        raise AssertionError("Expected second submission failure")
                frappe.db.commit()
            finally:
                frappe.db.rollback()
                frappe.set_user("Administrator")
                frappe.db.rollback()
            assert full()==before
            frappe.db.rollback()
            peers=[]
            journal_peers=[]
            frappe.set_user(checker)
            try:
                result=billing_interface_call(issuing,requesting,"post_correction",name=request)
                assert result==dict(credit_note=doc.credit_note,debit_note=doc.debit_note)
                for invoice_type,original_name,payment_name in payment_drafts:
                    peer=start_native_payment_race(invoice_type,original_name,payment_name)
                    peers.append((peer,invoice_type))
                for invoice_type,original_name,journal_name in journal_drafts:
                    peer=start_native_journal_race(invoice_type,original_name,journal_name)
                    journal_peers.append((peer,invoice_type))
                # Existing alternate checker race commits the correction winner.
                commit_correction_race("POSTING","ci-billing-both@example.invalid",issuing,requesting,batch.name,request,clock,day)
                for peer,invoice_type in peers:
                    finish_native_payment_race(peer,invoice_type)
                for peer,invoice_type in journal_peers:
                    finish_native_journal_race(peer,invoice_type)
            finally:
                for peer,invoice_type in peers+journal_peers:
                    if peer.poll() is None:
                        peer.kill()
                        peer.communicate()
                frappe.db.rollback()
                frappe.set_user("Administrator")
                frappe.db.rollback()
            after=full()
            doc.reload()
            assert doc.status=="Posted" and doc.posted_by==checker and doc.posted_at
            for table in before:
                if table not in (dt,"Sales Invoice","Sales Invoice Item","Purchase Invoice","Purchase Invoice Item","GL Entry","Payment Ledger Entry"):
                    assert after[table]==before[table],table
            note_names={doc.credit_note,doc.debit_note}
            for table in ("GL Entry","Payment Ledger Entry"):
                prior={row["name"]:row for row in before[table]}
                current={row["name"]:row for row in after[table]}
                assert all(current.get(name)==row for name,row in prior.items()),table
                new=[row for name,row in current.items() if name not in prior]
                assert len(new)==(4 if table=="GL Entry" else 2) and all(row["voucher_no"] in note_names for row in new),table
            for invoice,original,note in links:
                assert frappe.db.get_value(invoice,original,"docstatus")==1
                assert frappe.db.get_value(invoice,original,"outstanding_amount")==0
                assert frappe.db.get_value(invoice,note,"docstatus")==1
                ple=frappe.get_all("Payment Ledger Entry",filters={"voucher_type":invoice,"voucher_no":note},fields=["*"])
                assert len(ple)==1 and ple[0].amount==ple[0].amount_in_account_currency==-250
                assert ple[0].against_voucher_no==original and not ple[0].delinked
                assert not frappe.db.count("Stock Ledger Entry",{"voucher_type":invoice,"voucher_no":note})
            frappe.db.rollback()
            denied(submit,checker,ReturnPolicyError,"completely unpaid",after)
            for invoice,original,note in links:
                company=frappe.db.get_value(invoice,note,"company")
                try:
                    native_repost_rehearsal(company,day,invoice,note,worker=True)
                finally:
                    frappe.db.rollback()
                assert full()==after
                frappe.db.rollback()
            print("CCPC_NATIVE_REPOST_NOTES_PASS: submitted correction note native repost requests and accounting worker rejected",flush=True)
            print("CCPC_LEGACY_PAYMENT_REPOST_NOTES_PASS: two legacy jobs and direct endpoint calls denied without changing ledgers",flush=True)
            for invoice,original,note in links:
                def cancel():
                    d=frappe.get_doc(invoice,note)
                    d.flags.ignore_permissions=True
                    d.cancel()
                denied(cancel,"Administrator",frappe.PermissionError,"correction note is protected",after)
        # Repeat the actual DocType synchronization with a populated correction
        # record and submitted native notes; preserve the full protected datasets.
        frappe.reload_doc("ccpc_erp","doctype","ccpc_billing_correction_request",force=True)
        frappe.db.commit()
        frappe.clear_cache()
        assert full()==after
        from ccpcerp.ccpc_erp.intercompany_correction_request import _check_indexes
        _check_indexes()
        indexes=frappe.db.sql("SHOW INDEX FROM `tabCCPC Billing Correction Request`",as_dict=True)
        for field in ("credit_note","debit_note"):
            names={row.Key_name for row in indexes if row.Column_name==field and int(row.Non_unique)==0
                   and int(row.Seq_in_index)==1 and row.Sub_part is None}
            assert any(sum(row.Key_name==key for row in indexes)==1 for key in names)
        assert not frappe.get_meta(dt).permissions
        frappe.db.rollback()
        print("CCPC_POPULATED_CORRECTION_SCHEMA_SYNC_PASS: submitted native notes and correction evidence preserved, six unique indexes",flush=True)
        print("CCPC_PAIRED_CORRECTION_POSTING_PASS: both native notes submitted, four reversing GL and two negative PLE rows, original outstanding zero, second submit rollback and no stock movement",flush=True)
    finally:
        frappe.db.rollback()
        frappe.set_user("Administrator")
        for key in keys:
            frappe.conf.pop(key,None)
        frappe.db.rollback()



def payment_first_correction(state_path):
    """Terminal alternative rehearsal; keep committed native payment history."""
    import subprocess,select,time,re
    from datetime import datetime,timedelta
    from unittest.mock import patch
    from frappe.utils import getdate
    from ccpcerp.ccpc_erp import intercompany_invoice_drafts as invoices
    from ccpcerp.ccpc_erp import intercompany_correction_posting as posting
    from ccpcerp.ccpc_erp.linked_return_policy import ReturnPolicyError
    state=json.loads(state_path.read_text())
    issuing,requesting=state["company"],"CI Synthetic Beta"
    dt="CCPC Billing Correction Request"
    request="ci-full-correction-001"
    doc=frappe.get_doc(dt,request)
    assert doc.status=="Drafted" and doc.credit_note and doc.debit_note
    batch=frappe.get_doc("Intercompany Material Billing Batch",doc.billing_batch)
    day=getdate(batch.period_end)
    clock=datetime.combine(day+timedelta(days=1),datetime.min.time()).replace(hour=13)
    links=(("Sales Invoice",doc.sales_invoice,doc.credit_note),("Purchase Invoice",doc.purchase_invoice,doc.debit_note))
    cash=native_correction_cash_accounts((issuing,requesting))
    def full():
        data=snapshot()
        for table in (dt,"Intercompany Material Billing Batch","Intercompany Material Billing Item",
                      "Sales Invoice","Sales Invoice Item","Purchase Invoice","Purchase Invoice Item",
                      "Payment Ledger Entry","Sales Taxes and Charges","Purchase Taxes and Charges",
                      "Payment Entry","Payment Entry Reference"):
            data[table]=frappe.get_all(table,fields=["*"],order_by="name")
        return normalize(data)
    before=full()
    frappe.db.rollback()
    def verify_preserved(current):
        for table in before:
            if table not in ("Sales Invoice","Purchase Invoice","GL Entry","Payment Ledger Entry",
                             "Payment Entry","Payment Entry Reference"):
                assert current[table]==before[table],table
        for table in ("GL Entry","Payment Ledger Entry"):
            rows={row["name"]:row for row in current[table]}
            assert all(rows.get(row["name"])==row for row in before[table]),table
        for invoice,original,note in links:
            assert frappe.db.get_value(invoice,original,"docstatus")==1
            assert frappe.db.get_value(invoice,note,"docstatus")==0
            for ledger in ("GL Entry","Payment Ledger Entry","Stock Ledger Entry"):
                assert not frappe.db.count(ledger,{"voucher_type":invoice,"voucher_no":note})
        assert frappe.db.get_value(dt,request,"status")=="Drafted"
        assert not frappe.db.get_value(dt,request,"posted_at")
    payments=[]
    peer=None
    keys=("ccpc_intercompany_batch_review_pairs","ccpc_intercompany_invoice_draft_review_pairs",
          "ccpc_intercompany_correction_review_pairs","ccpc_intercompany_correction_draft_review_pairs",
          "ccpc_intercompany_correction_post_review_pairs","ccpc_intercompany_recharge_review_item")
    assert not any(frappe.conf.get(key) for key in keys)
    try:
        # Two genuine native partial payments in the winner transaction.
        for invoice,original,note in links:
            original_doc=frappe.get_doc(invoice,original)
            payments.append((invoice,original,native_correction_payment(original_doc,125,cash[original_doc.company])))
        paid=full()
        verify_preserved(paid)
        code="import sys,frappe\nfrom datetime import datetime\nfrom unittest.mock import patch\nfrom ccpcerp.ccpc_erp import intercompany_invoice_drafts as invoices\nfrom ccpcerp.ccpc_erp import intercompany_correction_posting as posting\nfrom ccpcerp.ccpc_erp.linked_return_policy import ReturnPolicyError\nsite,db,issuing,requesting,request,clock,day=sys.argv[1:]\nassert site==\"ci-upgrade.localhost\" and db==\"ci_ccpc_cross_run_upgrade\"\nfrappe.init(site,sites_path=\".\")\nfrappe.connect()\ntry:\n    assert frappe.db.sql(\"SELECT DATABASE()\")[0][0]==db\n    assert frappe.conf.pause_scheduler and frappe.conf.disable_scheduler\n    for key in (\"ccpc_intercompany_batch_review_pairs\",\"ccpc_intercompany_invoice_draft_review_pairs\",\n                \"ccpc_intercompany_correction_review_pairs\",\"ccpc_intercompany_correction_draft_review_pairs\",\n                \"ccpc_intercompany_correction_post_review_pairs\"):\n        frappe.conf[key]=[[issuing,requesting]]\n    frappe.conf[\"ccpc_intercompany_recharge_review_item\"]=\"CI-MATERIAL-RECHARGE\"\n    frappe.set_user(\"ci-billing-checker@example.invalid\")\n    doc=frappe.get_doc(\"CCPC Billing Correction Request\",request)\n    assert doc.status==\"Drafted\"\n    originals=((\"Sales Invoice\",doc.sales_invoice),(\"Purchase Invoice\",doc.purchase_invoice))\n    assert all(frappe.db.get_value(dt,name,\"outstanding_amount\")==250 for dt,name in originals)\n    print(\"CCPC_PAYMENT_FIRST_READY:\"+str(frappe.db.sql(\"SELECT CONNECTION_ID()\")[0][0]),flush=True)\n    with patch.object(invoices,\"now_datetime\",return_value=datetime.fromisoformat(clock)), patch.object(posting,\"nowdate\",return_value=day):\n        try:\n            posting.submit_correction_pair(request)\n        except frappe.QueryDeadlockError as exc:\n            cause=exc.__cause__\n            code=cause.args[0] if cause and cause.args and isinstance(cause.args[0],int) else 0\n            table=next((label for raw,label in ((\"tabSales Invoice\",\"sales\"),(\"tabPurchase Invoice\",\"purchase\")) if cause and raw in str(cause)),\"other\")\n            print(\"CCPC_PAYMENT_FIRST_CONFLICT:\"+str(code)+\":\"+table,flush=True)\n            assert code==1213 or (code==1020 and table in (\"sales\",\"purchase\"))\n            frappe.db.rollback()\n        except ReturnPolicyError as exc:\n            assert \"completely unpaid\" in str(exc)\n            frappe.db.rollback()\n            print(\"CCPC_PAYMENT_FIRST_POLICY_DENIED\",flush=True)\n        else:\n            frappe.db.rollback()\n            raise AssertionError(\"Concurrent correction accepted after committed payment\")\n        assert all(frappe.db.get_value(dt,name,\"outstanding_amount\")==125 for dt,name in originals)\n        assert frappe.db.get_value(\"CCPC Billing Correction Request\",request,\"status\")==\"Drafted\"\n        frappe.db.rollback()\n        try:\n            posting.submit_correction_pair(request)\n        except ReturnPolicyError as exc:\n            assert \"completely unpaid\" in str(exc)\n            frappe.db.rollback()\n        else:\n            frappe.db.rollback()\n            raise AssertionError(\"Fresh correction retry accepted paid original\")\n    print(\"CCPC_PAYMENT_FIRST_LOSER_AND_RETRY_REJECTED\",flush=True)\nfinally:\n    frappe.destroy()\n"
        peer=subprocess.Popen([sys.executable,"-B","-c",code,SITE,DB,issuing,requesting,request,
                              clock.isoformat(),str(day)],stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
        connection=None
        deadline=time.monotonic()+30
        while time.monotonic()<deadline:
            if not select.select([peer.stdout],[],[],1)[0]:
                continue
            line=peer.stdout.readline()
            if line.startswith("CCPC_PAYMENT_FIRST_READY:"):
                connection=int(line.split(":",1)[1])
                break
            if not line:
                break
        assert connection and connection!=frappe.db.sql("SELECT CONNECTION_ID()")[0][0]
        blocked=False
        deadline=time.monotonic()+20
        while time.monotonic()<deadline:
            for process in frappe.db.sql("SHOW FULL PROCESSLIST",as_dict=True):
                query=process.get("Info") or ""
                if int(process.get("Id") or 0)==connection and any(table in query for table in ("tabSales Invoice","tabPurchase Invoice")) and "FOR UPDATE" in query.upper():
                    blocked=True
                    break
            if blocked:
                break
            assert peer.poll() is None,"Correction peer exited before invoice lock"
            time.sleep(0.1)
        assert blocked,"Payment-first correction invoice row lock not observed"
        print("CCPC_PAYMENT_FIRST_RACE_LOCK_OBSERVED",flush=True)
        frappe.db.commit()
        output,errors=peer.communicate(timeout=45)
        for line in output.splitlines():
            if re.fullmatch(r"CCPC_PAYMENT_FIRST_(?:CONFLICT:[0-9]+:(?:sales|purchase|other)|POLICY_DENIED|LOSER_AND_RETRY_REJECTED)",line):
                print(line,flush=True)
        if peer.returncode:
            print("CCPC_PAYMENT_FIRST_CHILD_ERROR_CLASSES:"+str(re.findall(r"(?m)^([A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception)):",errors)[-4:]),flush=True)
            print("CCPC_PAYMENT_FIRST_CHILD_FRAMES:"+str(re.findall(r'File "[^"]*?([A-Za-z0-9_.-]+\.py|<string>)", line (\d+), in ([A-Za-z0-9_<>]+)',errors)[-10:]),flush=True)
        assert peer.returncode==0 and "CCPC_PAYMENT_FIRST_LOSER_AND_RETRY_REJECTED" in output.splitlines()
        assert full()==paid
        frappe.db.rollback()
        print("CCPC_PAYMENT_FIRST_CONCURRENCY_PASS: both native PHP125 payments committed; competing full correction rejected; exact snapshots preserved",flush=True)
        # Use genuine cancellation, never manually erase allocation history.
        for invoice,original,payment in payments:
            pe=frappe.get_doc("Payment Entry",payment)
            assert pe.docstatus==1
            pe.cancel()
            assert pe.docstatus==2
            assert frappe.db.get_value(invoice,original,"outstanding_amount")==250
            history=frappe.get_all("Payment Ledger Entry",filters={"voucher_type":"Payment Entry","voucher_no":payment,
                "against_voucher_type":invoice,"against_voucher_no":original},fields=["amount","amount_in_account_currency","delinked"])
            assert history and sum(row.amount for row in history if not row.delinked)==0
            assert sum(row.amount_in_account_currency for row in history if not row.delinked)==0
        frappe.db.commit()
        cancelled=full()
        verify_preserved(cancelled)
        frappe.db.rollback()
        for key in keys[:5]:
            frappe.conf[key]=[[issuing,requesting]]
        frappe.conf[keys[5]]="CI-MATERIAL-RECHARGE"
        with patch.object(invoices,"now_datetime",return_value=clock),patch.object(posting,"nowdate",return_value=str(day)):
            frappe.set_user("ci-billing-checker@example.invalid")
            try:
                posting.submit_correction_pair(request)
            except ReturnPolicyError as exc:
                assert "Prior payment or adjustment history" in str(exc)
                frappe.db.rollback()
            else:
                raise AssertionError("Cancelled payment history accepted for initial unpaid correction")
            finally:
                frappe.db.rollback()
                frappe.set_user("Administrator")
                frappe.db.rollback()
        assert full()==cancelled
        frappe.db.rollback()
        print("CCPC_CANCELLED_NATIVE_PAYMENT_HISTORY_PASS: both original balances restored to PHP250; historical payment evidence blocks correction",flush=True)
    finally:
        if peer is not None and peer.poll() is None:
            peer.kill()
            peer.communicate()
        frappe.db.rollback()
        frappe.set_user("Administrator")
        for key in keys:
            frappe.conf.pop(key,None)
        frappe.db.rollback()


def billing_desk(state_path):
    """Native Page synchronization and actual server asset/role checks."""
    state=json.loads(state_path.read_text())
    issuing,requesting=state["company"],"CI Synthetic Beta"
    page_name="ccpc-intercompany-billing"
    protected_tables=("Intercompany Material Billing Batch","Intercompany Material Billing Item",
                      "CCPC Billing Correction Request","Sales Invoice","Purchase Invoice",
                      "GL Entry","Payment Ledger Entry","Stock Ledger Entry")
    def full():
        return normalize({dt:frappe.get_all(dt,fields=["*"],order_by="name") for dt in protected_tables})
    before=full()
    frappe.db.rollback()
    frappe.reload_doc("ccpc_erp","page","ccpc_intercompany_billing",force=True)
    frappe.db.commit()
    frappe.clear_cache()
    page=frappe.get_doc("Page",page_name)
    assert page.module=="CCPC ERP" and page.standard=="Yes"
    assert {row.role for row in page.roles}=={"CCPC Billing Preparer","Finance Controller"}
    page.load_assets()
    assert 'frappe.pages["ccpc-intercompany-billing"].on_page_load' in page.script
    assert "ccpcerp.ccpc_erp.intercompany_billing_api." in page.script
    assert "ccpcBillingActions" in page.script
    assert "ccpcBillingRequestId" in page.script
    assert "list_billing_pairs" in page.script and "ccpcBillingColumns" in page.script
    assert "approve_and_create_invoices" not in page.script
    try:
        for actor,expected in (("ci-billing-maker@example.invalid",True),
                               ("ci-billing-checker@example.invalid",True),
                               ("ci-billing-system_manager@example.invalid",False)):
            frappe.set_user(actor)
            assert bool(frappe.get_doc("Page",page_name).is_permitted())==expected
            frappe.db.rollback()
    finally:
        frappe.set_user("Administrator")
        frappe.db.rollback()
    assert full()==before
    frappe.db.rollback()
    # Repeat synchronization after real billing and correction are populated.
    frappe.reload_doc("ccpc_erp","page","ccpc_intercompany_billing",force=True)
    frappe.db.commit()
    assert full()==before
    assert frappe.db.count("Page",{"name":page_name})==1
    frappe.db.rollback()
    print("CCPC_BILLING_DESK_PAGE_PASS: native Page synchronization, loaded assets, maker/checker role access, unrelated role denied, financial evidence unchanged",flush=True)


def multi_source_billing(state_path,*,mixed=False,mixed_uom=False,fractional=False,drift=False):
    """Terminal three-withdrawal native lifecycle; previous single-source modes retained."""
    from datetime import datetime,timedelta
    from contextlib import ExitStack
    from unittest.mock import patch
    from frappe.model.workflow import apply_workflow
    from frappe.permissions import add_permission
    from frappe.utils import getdate,get_last_day
    from ccpcerp.ccpc_erp.withdrawal_slip_stock import issue_withdrawal_slip
    from ccpcerp.ccpc_erp import intercompany_billing_api as api
    from ccpcerp.ccpc_erp import intercompany_batch_approval as approval
    from ccpcerp.ccpc_erp import intercompany_invoice_drafts as drafts
    from ccpcerp.ccpc_erp import intercompany_correction_request as requests
    from ccpcerp.ccpc_erp import intercompany_correction_drafts as corrections
    from ccpcerp.ccpc_erp import intercompany_correction_posting as posting
    from ccpcerp.ccpc_erp.linked_return_source import _integer,_billing_quantity,_billing_quantity_token
    state=json.loads(state_path.read_text())
    issuing,requesting=state["company"],"CI Synthetic Beta"
    issuer,preparer="ci-issuer@example.invalid","ci-preparer@example.invalid"
    maker,checker="ci-billing-maker@example.invalid","ci-billing-checker@example.invalid"
    batch_dt="Intercompany Material Billing Batch"
    item_dt="Intercompany Material Billing Item"
    request_dt="CCPC Billing Correction Request"
    keys=("ccpc_intercompany_issue_review_pairs","ccpc_intercompany_batch_review_pairs",
          "ccpc_intercompany_approval_review_pairs","ccpc_intercompany_invoice_draft_review_pairs",
          "ccpc_intercompany_invoice_post_review_pairs","ccpc_intercompany_correction_review_pairs",
          "ccpc_intercompany_correction_draft_review_pairs","ccpc_intercompany_correction_post_review_pairs")
    item_key="ccpc_intercompany_recharge_review_item"
    map_key="ccpc_intercompany_recharge_review_items_by_uom"
    assert not any(frappe.conf.get(key) for key in (*keys,item_key,map_key,api.UI_KEY))
    assert not mixed_uom or mixed
    assert not fractional or mixed_uom
    assert not drift or fractional
    existing=frappe.get_all("Withdrawal Slip",filters={"company":issuing,"requesting_company":requesting,
        "status":"Fully Issued"},pluck="name")
    assert len(existing)==1 and not frappe.db.count(batch_dt)
    first=frappe.get_doc("Withdrawal Slip",existing[0])
    first_voucher=frappe.get_doc("Stock Entry",frappe.db.get_value("Stock Entry",
        {"withdrawal_slip":first.name,"docstatus":1},"name"))
    day=getdate(first_voucher.posting_date)
    end=get_last_day(day)
    clock=datetime.combine(end+timedelta(days=1),datetime.min.time()).replace(hour=13)
    expected={first_voucher.items[0].name:(first.name,first_voucher.name,2,25000)}
    expected_dimensions={first_voucher.items[0].name:(state["item"],first.department,12500)}
    total_cents=57500 if fractional else (61500 if mixed else 75000)
    total=total_cents/100
    marker="CCPC_FRACTIONAL" if fractional else ("CCPC_MIXED_UOM" if mixed_uom else ("CCPC_MIXED_SOURCE" if mixed else "CCPC_MULTI_SOURCE"))
    def full():
        data=snapshot()
        for dt in (batch_dt,item_dt,"Sales Invoice","Sales Invoice Item","Purchase Invoice",
                   "Purchase Invoice Item","Payment Ledger Entry",request_dt):
            data[dt]=frappe.get_all(dt,fields=["*"],order_by="name")
        return normalize(data)
    try:
        frappe.conf[keys[0]]=[[issuing,requesting]]
        material=state["item"]
        second_department=first.department
        if mixed:
            original_item=frappe.get_doc("Item",state["item"])
            second_uom=original_item.stock_uom
            if mixed_uom:
                second_uom="Kg"
                assert second_uom!=original_item.stock_uom
                if not frappe.db.exists("UOM",second_uom):
                    frappe.get_doc(dict(doctype="UOM",uom_name=second_uom,must_be_whole_number=0)).insert()
                if fractional:
                    assert not frappe.db.get_value("UOM",second_uom,"must_be_whole_number")
            second=frappe.get_doc(dict(doctype="Item",item_code="CI-MIXED-MATERIAL-002",
                item_name="Synthetic second material",item_group=original_item.item_group,
                stock_uom=second_uom,is_stock_item=1,valuation_method="Moving Average")).insert()
            material=second.name
            second_department=frappe.get_doc(dict(doctype="Department",department_name="CI Mixed Consumption",
                company=requesting,is_group=0)).insert().name
            assert second_department!=first.department
            for rate in (60,100):
                receipt=frappe.get_doc(dict(doctype="Stock Entry",stock_entry_type="Material Receipt",
                    purpose="Material Receipt",company=issuing,items=[dict(item_code=material,
                    t_warehouse=state["warehouse"],qty=10,basic_rate=rate,allow_zero_valuation_rate=0)]))
                receipt.insert()
                receipt.submit()
                rows=frappe.get_all("Stock Ledger Entry",filters={"voucher_no":receipt.name,"is_cancelled":0},
                    fields=["actual_qty","stock_value_difference"])
                assert len(rows)==1 and rows[0].actual_qty==10
                assert _integer(rows[0].stock_value_difference,100)==rate*1000
            balance=frappe.db.get_value("Bin",{"item_code":material,"warehouse":state["warehouse"]},
                ["actual_qty","valuation_rate","stock_value"],as_dict=True)
            assert (balance.actual_qty,balance.valuation_rate,balance.stock_value)==(20,80,1600)
            frappe.db.commit()
        for qty,item_code,buyer_department,rate_cents in ((1,state["item"],first.department,12500),
                (2.5 if fractional else 3,material,second_department,8000 if mixed else 12500)):
            frappe.set_user(preparer)
            slip=frappe.get_doc(dict(doctype="Withdrawal Slip",requestor="Synthetic multi-source requester",
                company=issuing,requesting_company=requesting,department=buyer_department,
                work_for_department=state["department"],source_warehouse=state["warehouse"],
                physical_location="Synthetic plant",purpose="Synthetic multi-source maintenance",
                items=[dict(item_code=item_code,requested_qty=qty)])).insert()
            slip=apply_workflow(slip.as_dict(),"Approve & Send to Stockroom")
            assert slip.status=="Approved"
            frappe.db.commit()
            frappe.set_user(issuer)
            slip=apply_workflow(slip.as_dict(),"Start Review")
            slip.received_by="Synthetic multi-source receiver"
            slip.save()
            frappe.db.commit()
            result=issue_withdrawal_slip(slip.name)
            assert result["submitted"]==1
            frappe.db.commit()
            frappe.set_user("Administrator")
            frappe.db.rollback()
            voucher=frappe.get_doc("Stock Entry",result["name"])
            assert voucher.docstatus==1 and voucher.company==issuing
            assert getdate(voucher.posting_date)==day and len(voucher.items)==1
            row=voucher.items[0]
            assert row.transfer_qty==qty and row.item_code==item_code and _integer(row.basic_rate,100)==rate_cents
            assert row.withdrawal_slip_item==slip.items[0].name
            ledger=frappe.get_all("Stock Ledger Entry",filters={"voucher_no":voucher.name,"is_cancelled":0},
                fields=["actual_qty","stock_value_difference","company"])
            assert len(ledger)==1 and ledger[0].company==issuing and ledger[0].actual_qty==-qty
            assert _integer(ledger[0].stock_value_difference,100)==-qty*rate_cents
            gl=frappe.get_all("GL Entry",filters={"voucher_type":"Stock Entry","voucher_no":voucher.name,"is_cancelled":0},
                fields=["company","account","debit","credit"])
            assert all(g.company==issuing for g in gl)
            assert sum(_integer(g.debit,100) for g in gl)==sum(_integer(g.credit,100) for g in gl)==qty*rate_cents
            expected[row.name]=(slip.name,voucher.name,qty,qty*rate_cents)
            expected_dimensions[row.name]=(item_code,buyer_department,rate_cents)
        balance=frappe.db.get_value("Bin",{"item_code":state["item"],"warehouse":state["warehouse"]},
            ["actual_qty","valuation_rate","stock_value"],as_dict=True)
        assert (balance.actual_qty,balance.valuation_rate,balance.stock_value)==((14,125,1750) if mixed else (11,125,1375))
        if mixed:
            second_balance=frappe.db.get_value("Bin",{"item_code":material,"warehouse":state["warehouse"]},
                ["actual_qty","valuation_rate","stock_value"],as_dict=True)
            assert (second_balance.actual_qty,second_balance.valuation_rate,second_balance.stock_value)==((17.5,80,1400) if fractional else (17,80,1360))
        assert len(expected)==3 and sum(v[3] for v in expected.values())==total_cents
        frappe.db.rollback()
        print(marker+"_ISSUES_PASS: three posted withdrawals, exact stock issue cost PHP"+str(total),flush=True)
        frappe.reload_doc("ccpc_erp","doctype","ccpc_billing_correction_request",force=True)
        frappe.db.commit()
        frappe.clear_cache()
        if fractional:
            from ccpcerp.ccpc_erp.intercompany_billing_source import read_billing_source
            from ccpcerp.ccpc_erp.linked_return_policy import ReturnPolicyError,allocate_return
            from ccpcerp.ccpc_erp.intercompany_batch_prepare import _rows
            import hashlib
            row_id=next(row_id for row_id,dims in expected_dimensions.items() if dims[0]==material)
            slip_name,voucher_name,qty,cents=expected[row_id]
            assert qty==2.5 and cents==20000
            child=frappe.db.get_value("Stock Entry Detail",row_id,"withdrawal_slip_item")
            sle=frappe.db.get_value("Stock Ledger Entry",{"voucher_no":voucher_name,"is_cancelled":0},"name")
            gl=frappe.get_all("GL Entry",filters={"voucher_type":"Stock Entry","voucher_no":voucher_name,"is_cancelled":0},
                fields=["name","debit","credit"])
            assert child and sle and len(gl)==2
            args=(slip_name,voucher_name,row_id,issuing,requesting,day,end)
            def read():
                frappe.set_user(maker)
                return read_billing_source(*args)
            baseline=full()
            frappe.db.rollback()
            source=read()
            assert source.quantity==_billing_quantity("2.5") and source.cost_cents==20000 and source.unit_cost_cents==8000
            frappe.db.rollback()
            frappe.set_user("Administrator")
            frappe.db.rollback()
            def subcent():
                frappe.db.set_value("Stock Ledger Entry",sle,"stock_value_difference",-199.99,update_modified=False)
                for row in gl:
                    frappe.db.set_value("GL Entry",row.name,{"debit":199.99 if row.debit else 0,
                        "credit":199.99 if row.credit else 0},update_modified=False)
            cases=(
                (lambda:frappe.db.set_value("UOM",second_uom,"must_be_whole_number",1,update_modified=False),"not permitted by the source UOM"),
                (lambda:frappe.db.set_value("Stock Entry Detail",row_id,"transfer_qty",2.5001,update_modified=False),"exact to three decimal places"),
                (lambda:frappe.db.set_value("Withdrawal Slip Item",child,"issued_qty",2,update_modified=False),"Original issue tracking mismatch"),
                (lambda:frappe.db.set_value("Withdrawal Slip Item",child,{"returned_qty":0.5,"net_used_qty":2},update_modified=False),"without recorded returns"),
                (subcent,"cost per stock unit must be exact in cents"),
            )
            for mutate,reason in cases:
                try:
                    mutate()
                    try:
                        read()
                    except ReturnPolicyError as exc:
                        assert reason in str(exc)
                    else:
                        raise AssertionError("Invalid fractional source accepted")
                finally:
                    frappe.db.rollback()
                    frappe.set_user("Administrator")
                    frappe.db.rollback()
                assert full()==baseline
                frappe.db.rollback()
            try:
                allocate_return(issued_qty=2.5,issue_cost_cents=20000,returned_qty=0,returned_cost_cents=0,requested_qty=1)
            except ReturnPolicyError as exc:
                assert "Whole units" in str(exc)
            else:
                raise AssertionError("Physical return policy unexpectedly accepts fractions")
            assert _billing_quantity_token("2.500")=="2.5" and _billing_quantity_token("2.000")==2
            print("CCPC_FRACTIONAL_SOURCE_DENIALS_PASS: five invalid source cases, legacy physical return scope unchanged",flush=True)
        original,recharge,perpetual,accounts,customer,supplier=setup_billing_invoice_masters(state,issuing,requesting,checker)
        recharge_by_uom={original.stock_uom:recharge.name}
        if mixed_uom:
            second_recharge=frappe.get_doc(dict(doctype="Item",item_code="CI-MATERIAL-RECHARGE-KG",
                item_name="Synthetic consumed material recharge Kg",item_group=original.item_group,
                stock_uom=second_uom,is_stock_item=0,is_fixed_asset=0,is_purchase_item=1,is_sales_item=1)).insert()
            recharge_by_uom[second_uom]=second_recharge.name
            frappe.db.commit()
        if drift:
            alternate=frappe.get_doc(dict(doctype="Item",item_code="CI-MATERIAL-RECHARGE-KG-ALTERNATE",
                item_name="Synthetic alternate Kg recharge",item_group=original.item_group,stock_uom=second_uom,
                is_stock_item=0,is_fixed_asset=0,is_purchase_item=1,is_sales_item=1)).insert().name
            center=frappe.get_doc("Cost Center",frappe.db.get_value("Company",requesting,"cost_center"))
            alternate_center=frappe.get_doc(dict(doctype="Cost Center",cost_center_name="CI Alternate Billing Center",
                company=requesting,parent_cost_center=center.parent_cost_center,is_group=0)).insert().name
            assert alternate_center!=center.name
            frappe.db.commit()
        # Native mapper rights for correction drafts, matching accepted fixture.
        role="CCPC CI Billing Master Read Only"
        for dt in ("Sales Invoice","Purchase Invoice"):
            if not frappe.db.exists("Custom DocPerm",{"parent":dt,"role":role,"permlevel":0}):
                add_permission(dt,role,0)
            perm=frappe.db.get_value("Custom DocPerm",{"parent":dt,"role":role,"permlevel":0},"name")
            frappe.db.set_value("Custom DocPerm",perm,"create",1)
            rights=frappe.db.get_value("Custom DocPerm",perm,["read","create","write","submit","cancel","delete"],as_dict=True)
            assert rights.read and rights.create and not any(rights[x] for x in ("write","submit","cancel","delete"))
            frappe.clear_cache(doctype=dt)
        frappe.db.commit()
        frappe.clear_cache(user=checker)
        for key in keys[1:]:
            frappe.conf[key]=[[issuing,requesting]]
        if mixed_uom:
            frappe.conf[map_key]=recharge_by_uom
        else:
            frappe.conf[item_key]=recharge.name
        before=full()
        frappe.db.rollback()
        def act(actor,action,**kwargs):
            frappe.set_user(actor)
            try:
                result=billing_interface_call(issuing,requesting,action,**kwargs)
                frappe.db.commit()
                return result
            finally:
                frappe.db.rollback()
                frappe.set_user("Administrator")
                frappe.db.rollback()
        def drift_denials(action,name):
            """No successful mutation or commit is permitted in a denial case."""
            from ccpcerp.ccpc_erp.linked_return_policy import ReturnPolicyError
            def masters():
                return normalize({dt:frappe.get_all(dt,fields=["*"],order_by="name") for dt in
                    ("Item","Company","Account","Cost Center","Customer","Supplier","Party Account")})
            baseline=full()
            master_baseline=masters()
            frappe.db.rollback()
            def set_value(dt,name,field,value):
                frappe.db.set_value(dt,name,field,value,update_modified=False)
                frappe.clear_document_cache(dt,name)
            def change_mapping():
                frappe.conf[map_key]={**recharge_by_uom,second_uom:alternate}
            def remove_mapping():
                frappe.conf[map_key]={original.stock_uom:recharge.name}
            def revoke_scope():
                frappe.conf[keys[4 if action=="post_invoices" else 7]]=[[requesting,issuing]]
            customer_account=frappe.db.get_value("Party Account",{"parent":customer,"parenttype":"Customer",
                "company":issuing},"name")
            assert customer_account
            cases=(
                ("alternate-recharge",change_mapping,"row mismatch: recharge_item"),
                ("missing-uom",remove_mapping,"every source UOM"),
                ("disabled-recharge",lambda:set_value("Item",second_recharge.name,"disabled",1),"enabled non-stock"),
                ("disabled-income-account",lambda:set_value("Account",accounts[issuing]["6050"],"disabled",1),"enabled PHP ledger"),
                ("changed-cost-center",lambda:set_value("Company",requesting,"cost_center",alternate_center),"row mismatch: cost_center"),
                ("disabled-party",lambda:set_value("Customer",customer,"disabled",1),"Exactly one enabled internal invoice party required"),
                ("changed-party-account",lambda:set_value("Party Account",customer_account,"account",accounts[issuing]["2121"]),"Internal party account mismatch"),
                ("reversed-posting-scope",revoke_scope,"posting review is disabled"),
            )
            for label,mutate,reason in cases:
                try:
                    mutate()
                    frappe.set_user(checker)
                    try:
                        billing_interface_call(issuing,requesting,action,name=name)
                    except (frappe.ValidationError,frappe.PermissionError,ReturnPolicyError) as exc:
                        assert reason.lower() in str(exc).lower(),label
                    else:
                        raise AssertionError("Configuration drift accepted: "+label)
                finally:
                    frappe.db.rollback()
                    frappe.set_user("Administrator")
                    frappe.conf[map_key]=recharge_by_uom.copy()
                    frappe.conf[keys[4]]=frappe.conf[keys[7]]=[[issuing,requesting]]
                    frappe.clear_cache()
                    frappe.db.rollback()
                assert full()==baseline and masters()==master_baseline,label
                frappe.db.rollback()
            print("CCPC_CONFIG_DRIFT_PASS:"+action+": eight reason-specific denials and exact rollback",flush=True)

        def committed_predraft_denials(action,name):
            """Commit invalid synthetic masters before a fresh checker transaction.
            The application must reject the action without writing financial rows.
            Restore the exact prior fixture values in a separate transaction.
            """
            from ccpcerp.ccpc_erp.linked_return_policy import ReturnPolicyError
            def masters():
                return normalize({dt:frappe.get_all(dt,fields=["*"],order_by="name") for dt in
                    ("Item","Company","Account","Cost Center","Customer","Supplier","Party Account")})
            baseline=full()
            master_baseline=masters()
            customer_account=frappe.db.get_value("Party Account",{"parent":customer,"parenttype":"Customer",
                "company":issuing},"name")
            assert customer_account
            cases=[
                ("disabled-recharge","Item",second_recharge.name,"disabled",1,"enabled non-stock"),
                ("disabled-income-account","Account",accounts[issuing]["6050"],"disabled",1,"enabled PHP ledger"),
                ("disabled-customer","Customer",customer,"disabled",1,"Exactly one enabled internal invoice party required"),
                ("disabled-supplier","Supplier",supplier,"disabled",1,"Exactly one enabled internal invoice party required"),
                ("changed-party-account","Party Account",customer_account,"account",accounts[issuing]["2121"],"Internal party account mismatch"),
            ]
            if action=="create_correction_drafts":
                cases.append(("changed-cost-center","Company",requesting,"cost_center",alternate_center,"row mismatch: cost_center"))
            frappe.db.rollback()
            for label,dt,record,field,value,reason in cases:
                previous=frappe.db.get_value(dt,record,field)
                assert previous!=value,label
                frappe.db.rollback()
                try:
                    frappe.db.set_value(dt,record,field,value,update_modified=False)
                    frappe.db.commit()
                    frappe.clear_cache()
                    assert frappe.db.get_value(dt,record,field)==value,label
                    changed_masters=masters()
                    assert changed_masters!=master_baseline,label
                    frappe.db.rollback()
                    frappe.set_user(checker)
                    try:
                        kwargs=dict(name=name)
                        if action=="create_correction_drafts":
                            kwargs["posting_date"]=str(end)
                        billing_interface_call(issuing,requesting,action,**kwargs)
                    except (frappe.ValidationError,frappe.PermissionError,ReturnPolicyError) as exc:
                        assert reason.lower() in str(exc).lower(),label
                        # Deliberately commit after the caught denial: no partial
                        # drafts, batch mutations or accounting rows may survive.
                        frappe.db.commit()
                    else:
                        raise AssertionError("Committed pre-draft master drift accepted: "+label)
                    finally:
                        frappe.db.rollback()
                        frappe.set_user("Administrator")
                    assert full()==baseline and masters()==changed_masters,label
                    frappe.db.rollback()
                    print("CCPC_COMMITTED_PREDRAFT_CASE_PASS:"+action+":"+label,flush=True)
                finally:
                    frappe.db.rollback()
                    frappe.set_user("Administrator")
                    frappe.db.set_value(dt,record,field,previous,update_modified=False)
                    frappe.db.commit()
                    frappe.clear_cache()
                assert full()==baseline and masters()==master_baseline,label
                frappe.db.rollback()
            print("CCPC_COMMITTED_PREDRAFT_PASS:"+action+":"+str(len(cases))+
                  " committed invalid master changes rejected; exact financial and master restoration",flush=True)

        def concurrent_master_denials(action,name):
            import subprocess,select,time,re
            def masters():
                return normalize({dt:frappe.get_all(dt,fields=["*"],order_by="name") for dt in
                    ("Item","Company","Account","Cost Center","Customer","Supplier","Party Account")})
            baseline=full()
            master_baseline=masters()
            frappe.db.rollback()
            for dt,record in (("Item",second_recharge.name),("Account",accounts[issuing]["6050"])):
                assert not frappe.db.get_value(dt,record,"disabled")
                frappe.db.rollback()
                peer=None
                try:
                    # A real committed competing write, not a patched DB read.
                    frappe.db.set_value(dt,record,"disabled",1,update_modified=False)
                    parent_connection=frappe.db.sql("SELECT CONNECTION_ID()")[0][0]
                    args=dict(action=action,name=name,doctype=dt,record=record,checker=checker,
                        issuing=issuing,requesting=requesting,day=str(end),clock=clock.isoformat(),
                        config={k:frappe.conf[k] for k in (*keys,map_key)})
                    peer=subprocess.Popen([sys.executable,"-B",str(Path(__file__).resolve().with_name("test_master_change_race_peer.py")),
                        json.dumps(args)],stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
                    connection=None
                    deadline=time.monotonic()+30
                    while time.monotonic()<deadline:
                        if not select.select([peer.stdout],[],[],1)[0]:
                            continue
                        line=peer.stdout.readline()
                        if line.startswith("CCPC_MASTER_RACE_READY:"):
                            connection=int(line.split(":",1)[1])
                            break
                        if not line:
                            break
                    assert connection and connection!=parent_connection,"Master peer readiness missing"
                    deadline=time.monotonic()+20
                    observed=0
                    while time.monotonic()<deadline:
                        waiting=False
                        for process in frappe.db.sql("SHOW FULL PROCESSLIST",as_dict=True):
                            query=process.get("Info") or ""
                            if (int(process.get("Id") or 0)==connection and ("tab"+dt) in query
                                    and "FOR UPDATE" in query.upper() and "disabled" in query
                                    and record in query):
                                waiting=True
                                break
                        observed=observed+1 if waiting else 0
                        if observed>=3:
                            break
                        assert peer.poll() is None,"Master peer exited before lock observed"
                        time.sleep(0.15)
                    assert observed>=3,"Expected master row lock not observed"
                    print("CCPC_MASTER_RACE_LOCK_PASS:"+action+":"+dt,flush=True)
                    frappe.db.commit()
                    output,errors=peer.communicate(timeout=60)
                    for line in output.splitlines():
                        if re.fullmatch(r"CCPC_MASTER_RACE_(?:CONFLICT:[0-9]+|POLICY_DENIED|RETRY_DENIED)",line):
                            print(line,flush=True)
                    if peer.returncode:
                        print("Master peer error classes: "+str(re.findall(r"(?m)^([A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception)):",errors)[-4:]),flush=True)
                        print("Master peer error frames: "+str(re.findall(r'File "[^"]*/([A-Za-z0-9_.-]+)", line (\d+), in ([A-Za-z0-9_<>]+)',errors)[-10:]),flush=True)
                    assert peer.returncode==0 and "CCPC_MASTER_RACE_RETRY_DENIED" in output.splitlines()
                    assert frappe.db.get_value(dt,record,"disabled")==1
                    assert full()==baseline,"Competing master write changed financial records"
                    expected=json.loads(json.dumps(master_baseline))
                    rows=[row for row in expected[dt] if row["name"]==record]
                    assert len(rows)==1
                    rows[0]["disabled"]=1
                    assert masters()==expected,"Unexpected committed master mutation"
                    frappe.db.rollback()
                finally:
                    frappe.db.rollback()
                    if peer is not None and peer.poll() is None:
                        peer.kill()
                        peer.communicate()
                    frappe.set_user("Administrator")
                    frappe.db.set_value(dt,record,"disabled",0,update_modified=False)
                    frappe.db.commit()
                    frappe.clear_cache()
                assert full()==baseline and masters()==master_baseline
                frappe.db.rollback()
                print("CCPC_MASTER_RACE_CASE_PASS:"+action+":"+dt,flush=True)
            print("CCPC_MASTER_RACE_PASS:"+action+":2",flush=True)

        name=act(maker,"prepare_batch",issuing=issuing,requesting=requesting,month=str(day))["name"]
        batch=frappe.get_doc(batch_dt,name)
        assert batch.status=="Draft" and batch.line_count==len(batch.items)==3 and batch.total_amount==total
        assert {row.stock_entry_detail:(row.withdrawal_slip,row.stock_entry,_billing_quantity(row.quantity),
                _integer(row.frozen_basic_amount,100)) for row in batch.items}==expected
        assert {row.stock_entry_detail:(row.item_code,row.requesting_department,_integer(row.frozen_basic_rate,100)) for row in batch.items}==expected_dimensions
        expected_uoms={row_id:frappe.db.get_value("Item",dims[0],"stock_uom") for row_id,dims in expected_dimensions.items()}
        assert {row.stock_entry_detail:row.stock_uom for row in batch.items}==expected_uoms
        if mixed_uom:
            assert set(expected_uoms.values())=={original.stock_uom,second_uom}
        frappe.set_user(checker)
        try:
            context=billing_interface_call(issuing,requesting,"get_billing_context",issuing=issuing,
                requesting=requesting,month=str(day),actor_role="checker")
            assert context["batch"]["total_cents"]==total_cents and len(context["lines"])==3
            assert {row["stock_entry_detail"]:(row["withdrawal_slip"],row["stock_entry"],_billing_quantity(row["quantity"]),
                row["amount_cents"]) for row in context["lines"]}==expected
            assert {row["stock_entry_detail"]:(row["item_code"],row["requesting_department"],row["unit_cost_cents"]) for row in context["lines"]}==expected_dimensions
            assert {row["stock_entry_detail"]:row["stock_uom"] for row in context["lines"]}==expected_uoms
            if fractional:
                assert [row["quantity"] for row in context["lines"] if row["stock_uom"]==second_uom]==["2.5"]
        finally:
            frappe.db.rollback()
            frappe.set_user("Administrator")
            frappe.db.rollback()
        frozen=full()
        for dt in before:
            if dt not in (batch_dt,item_dt):
                assert frozen[dt]==before[dt],dt
        frappe.db.rollback()
        print(marker+"_BATCH_PASS: all three unique source claims, exact dimensions and authorized context; no financial mutation",flush=True)
        with ExitStack() as stack:
            for module,field,value in ((approval,"now_datetime",clock),(drafts,"now_datetime",clock),
                    (requests,"now_datetime",clock),(corrections,"nowdate",str(end)),
                    (posting,"nowdate",str(end)),(posting,"now_datetime",clock)):
                stack.enter_context(patch.object(module,field,return_value=value))
            act(checker,"approve_batch",name=name)
            batch.reload()
            assert batch.status=="Approved" and batch.approved_by==checker and batch.review_approval_digest
            if fractional:
                # Independent reproduction of the accepted legacy whole-quantity
                # digest from actual frozen whole-unit rows in this batch.
                from ccpcerp.ccpc_erp.intercompany_batch_prepare import _rows
                frappe.set_user(checker)
                try:
                    rows=_rows(issuing,requesting,getdate(batch.period_start),end,claimed_batch=name)
                    whole=[row for row in rows if _billing_quantity(row["quantity"])==int(row["quantity"])]
                    assert len(whole)==2
                    cents=sum(_integer(row["frozen_basic_amount"],100) for row in whole)
                    numeric={"quantity":1,"frozen_basic_rate":100,"frozen_basic_amount":100,
                             "valuation_rate_snapshot":100,"amount_snapshot":100}
                    payload={"batch":name,"scope":batch.review_scope_key,"maker":batch.owner,"checker":checker,
                             "approved_on":str(batch.approved_on),"total_cents":cents,
                             "rows":[{field:(_integer(value,numeric[field]) if field in numeric else str(value or ""))
                                      for field,value in row.items()} for row in whole]}
                    legacy=hashlib.sha256(json.dumps(payload,ensure_ascii=False,sort_keys=True,separators=(",",":")).encode("utf-8")).hexdigest()
                    assert approval.approval_digest(name,batch.review_scope_key,batch.owner,checker,batch.approved_on,cents,whole)==legacy
                    assert approval.approval_digest(name,batch.review_scope_key,batch.owner,checker,batch.approved_on,total_cents,rows)==batch.review_approval_digest
                finally:
                    frappe.db.rollback()
                    frappe.set_user("Administrator")
                    frappe.db.rollback()
                print("CCPC_FRACTIONAL_DIGEST_PASS: exact fractional digest and independent legacy whole-unit digest",flush=True)
            if mixed_uom:
                approved=full()
                frappe.db.rollback()
                invalid=(
                    (None,recharge.name,"Recharge Item UOM must match"),
                    ({original.stock_uom:recharge.name},None,"every source UOM"),
                    ({original.stock_uom:recharge.name,second_uom:recharge.name},None,"Distinct recharge Items"),
                    ({original.stock_uom:recharge.name,second_uom:material},None,"enabled non-stock"),
                    ({original.stock_uom:second_recharge.name,second_uom:recharge.name},None,"Recharge Item UOM must match"),
                    (recharge_by_uom,recharge.name,"not both"),
                    ([],None,"Invalid explicit recharge Item UOM mapping"),
                )
                for mapping,single,reason in invalid:
                    frappe.conf.pop(map_key,None)
                    frappe.conf.pop(item_key,None)
                    if mapping is not None:
                        frappe.conf[map_key]=mapping
                    if single is not None:
                        frappe.conf[item_key]=single
                    try:
                        act(checker,"create_invoice_drafts",name=name)
                    except frappe.ValidationError as exc:
                        assert reason in str(exc)
                    else:
                        raise AssertionError("Invalid recharge UOM configuration accepted")
                    assert full()==approved
                    frappe.db.rollback()
                frappe.conf.pop(item_key,None)
                frappe.conf[map_key]=recharge_by_uom
                print("CCPC_MIXED_UOM_CONFIG_DENIALS_PASS: seven invalid mappings rejected, no invoice or ledger mutation",flush=True)
            if drift and os.environ.get("CCPC_COMMITTED_PREDRAFT_REVIEW")=="1":
                committed_predraft_denials("create_invoice_drafts",name)
            if drift and os.environ.get("CCPC_MASTER_RACE_REVIEW")=="1":
                concurrent_master_denials("create_invoice_drafts",name)
            pair=act(checker,"create_invoice_drafts",name=name)
            links=(("Sales Invoice",pair["sales_invoice"]),("Purchase Invoice",pair["purchase_invoice"]))
            for dt,invoice_name in links:
                invoice=frappe.get_doc(dt,invoice_name)
                assert invoice.docstatus==0 and invoice.grand_total==total and len(invoice.items)==3
                assert not invoice.update_stock and not invoice.taxes
                for row,source in zip(invoice.items,batch.items):
                    assert row.qty==source.quantity and row.rate==source.frozen_basic_rate
                    if dt=="Purchase Invoice":
                        assert row.department==source.requesting_department
                    assert row.net_amount==source.frozen_basic_amount
                    assert row.description==drafts._description(source) and row.item_code==recharge_by_uom[source.stock_uom]
                    assert row.uom==source.stock_uom and row.conversion_factor==1
            frappe.db.rollback()
            if drift:
                drift_denials("post_invoices",name)
            if drift and os.environ.get("CCPC_MASTER_RACE_REVIEW")=="1":
                concurrent_master_denials("post_invoices",name)
            assert act(checker,"post_invoices",name=name)==pair
            for dt,invoice_name in links:
                invoice=frappe.get_doc(dt,invoice_name)
                assert invoice.docstatus==1 and invoice.outstanding_amount==total
                gl=frappe.get_all("GL Entry",filters={"voucher_type":dt,"voucher_no":invoice_name,"is_cancelled":0},fields=["*"])
                assert sum(_integer(row.debit,100) for row in gl)==sum(_integer(row.credit,100) for row in gl)==total_cents
                ple=frappe.get_all("Payment Ledger Entry",filters={"voucher_type":dt,"voucher_no":invoice_name},fields=["*"])
                assert sum(_integer(row.amount,100) for row in ple)==total_cents
                if dt=="Purchase Invoice":
                    by_department={}
                    for row in gl:
                        if row.account==accounts[requesting]["5150"]:
                            by_department[row.department]=by_department.get(row.department,0)+_integer(row.debit-row.credit,100)
                    expected_department={}
                    for source in batch.items:
                        dep=source.requesting_department
                        expected_department[dep]=expected_department.get(dep,0)+_integer(source.frozen_basic_amount,100)
                    assert by_department==expected_department
                    if mixed:
                        assert by_department=={first.department:37500,second_department:20000 if fractional else 24000}
            invoiced=full()
            for dt in ("Stock Ledger Entry","Bin",item_dt):
                assert invoiced[dt]==frozen[dt],dt
            frappe.db.rollback()
            print(marker+"_INVOICE_PASS: three rows per native invoice, exact GL/PLE and Department costs, stock unchanged",flush=True)
            req="ci-multi-source-correction-001"
            assert act(maker,"request_correction",name=name,request_id=req,reason="Synthetic multi-source full correction")==dict(name=req)
            act(checker,"approve_correction",name=req)
            if drift and os.environ.get("CCPC_COMMITTED_PREDRAFT_REVIEW")=="1":
                committed_predraft_denials("create_correction_drafts",req)
            if drift and os.environ.get("CCPC_MASTER_RACE_REVIEW")=="1":
                concurrent_master_denials("create_correction_drafts",req)
            notes=act(checker,"create_correction_drafts",name=req,posting_date=str(end))
            note_links=(("Sales Invoice",pair["sales_invoice"],notes["credit_note"]),
                        ("Purchase Invoice",pair["purchase_invoice"],notes["debit_note"]))
            for dt,invoice_name,note_name in note_links:
                note=frappe.get_doc(dt,note_name)
                assert note.docstatus==0 and note.return_against==invoice_name and note.grand_total==-total
                assert len(note.items)==3 and not note.update_stock
                assert [row.qty for row in note.items]==[-row.quantity for row in batch.items]
                assert [row.rate for row in note.items]==[row.frozen_basic_rate for row in batch.items]
                assert [row.uom for row in note.items]==[row.stock_uom for row in batch.items]
                assert [row.item_code for row in note.items]==[recharge_by_uom[row.stock_uom] for row in batch.items]
                assert all(row.conversion_factor==1 for row in note.items)
                if dt=="Purchase Invoice":
                    assert [row.department for row in note.items]==[row.requesting_department for row in batch.items]
            frappe.db.rollback()
            if drift:
                drift_denials("post_correction",req)
            if drift and os.environ.get("CCPC_MASTER_RACE_REVIEW")=="1":
                concurrent_master_denials("post_correction",req)
            assert act(checker,"post_correction",name=req)==notes
            for dt,invoice_name,note_name in note_links:
                assert frappe.db.get_value(dt,invoice_name,"outstanding_amount")==0
                assert frappe.db.get_value(dt,note_name,"docstatus")==1
                ple=frappe.get_all("Payment Ledger Entry",filters={"voucher_type":dt,"voucher_no":note_name},fields=["*"])
                assert sum(_integer(row.amount,100) for row in ple)==-total_cents
                assert all(row.against_voucher_no==invoice_name and not row.delinked for row in ple)
                if dt=="Purchase Invoice":
                    reversal={}
                    for row in frappe.get_all("GL Entry",filters={"voucher_type":dt,"voucher_no":note_name,"is_cancelled":0},fields=["*"]):
                        if row.account==accounts[requesting]["5150"]:
                            reversal[row.department]=reversal.get(row.department,0)+_integer(row.credit-row.debit,100)
                    assert reversal==expected_department
            corrected=full()
            for dt in ("Stock Ledger Entry","Bin",item_dt,batch_dt):
                assert corrected[dt]==invoiced[dt],dt
            for dt in ("GL Entry","Payment Ledger Entry"):
                current={row["name"]:row for row in corrected[dt]}
                assert all(current.get(row["name"])==row for row in invoiced[dt]),dt
            assert frappe.db.get_value(request_dt,req,"status")=="Posted"
            frappe.db.rollback()
            print(marker+"_CORRECTION_PASS: all three lines reversed, exact Department reversal, zero outstanding, original ledgers and stock preserved",flush=True)
    finally:
        frappe.db.rollback()
        frappe.set_user("Administrator")
        for key in (*keys,item_key,map_key):
            frappe.conf.pop(key,None)
        frappe.db.rollback()


def mixed_source_billing(state_path):
    return multi_source_billing(state_path,mixed=True)


def mixed_uom_billing(state_path):
    return multi_source_billing(state_path,mixed=True,mixed_uom=True)


def fractional_billing(state_path):
    return multi_source_billing(state_path,mixed=True,mixed_uom=True,fractional=True)


def configuration_drift_billing(state_path):
    return multi_source_billing(state_path,mixed=True,mixed_uom=True,fractional=True,drift=True)


def fractional_return_regression(state_path):
    """Actual same-company return/reversal on the new fractional billing pin."""
    from ccpcerp.ccpc_erp.linked_return_api import get_return_context,submit_return,submit_reversal
    from ccpcerp.ccpc_erp.linked_return_source import read_original_issue,_integer
    from ccpcerp.ccpc_erp.linked_return_policy import ReturnPolicyError
    state=json.loads(state_path.read_text())
    actor,peer=state["actors"]
    slip=state["slip"]
    record_dt="CCPC Material Return"
    reversal_dt="CCPC Material Return Reversal"
    original_return="ci-upgrade-return-001"
    original_reversal="ci-upgrade-reversal-001"
    new_return="ci-fractional-regression-return-001"
    new_reversal="ci-fractional-regression-reverse-001"
    def full():
        data=snapshot()
        for dt in (record_dt,reversal_dt):
            data[dt]=frappe.get_all(dt,fields=["*"],order_by="name")
        return normalize(data)
    def balance(qty,returned):
        bin=frappe.db.get_value("Bin",{"item_code":state["item"],"warehouse":state["warehouse"]},
            ["actual_qty","valuation_rate","stock_value"],as_dict=True)
        assert (bin.actual_qty,bin.valuation_rate,bin.stock_value)==(qty,125,qty*125)
        item=frappe.get_doc("Withdrawal Slip",slip).items[0]
        assert (item.issued_qty,item.returned_qty,item.net_used_qty)==(3,returned,3-returned)
    before=full()
    assert len(before[record_dt])==len(before[reversal_dt])==1
    assert before[record_dt][0]["name"]==original_return and before[reversal_dt][0]["name"]==original_reversal
    balance(17,0)
    source=read_original_issue(slip,state["issue"],state["row"],allow_history=True)
    assert type(source.quantity) is int and source.quantity==3 and source.cost_cents==37500
    frappe.db.rollback()
    def as_actor(user,operation,commit=False):
        frappe.set_user(user)
        try:
            result=operation()
            if commit:
                frappe.db.commit()
            return result
        finally:
            frappe.db.rollback()
            frappe.set_user("Administrator")
            frappe.db.rollback()
    def denied(user,operation,reason):
        try:
            as_actor(user,operation)
        except (frappe.ValidationError,ReturnPolicyError) as exc:
            assert reason.lower() in str(exc).lower()
        else:
            raise AssertionError("Invalid physical return operation accepted")
    ctx=as_actor(actor,lambda:get_return_context(slip))
    assert (ctx["issued_qty"],ctx["returned_qty"],ctx["remaining_qty"],ctx["unit_cost_cents"])==(3,0,3,12500)
    assert len(ctx["records"])==1 and ctx["records"][0]["reversed"]
    # The physical return reader must reject a fractional transfer quantity
    # before checking the remaining source tracking. Roll back the fixture.
    try:
        frappe.db.set_value("Stock Entry Detail",state["row"],"transfer_qty",2.5,update_modified=False)
        try:
            read_original_issue(slip,state["issue"],state["row"],allow_history=True)
        except ReturnPolicyError as exc:
            # _integer wraps its nonintegral ReturnPolicyError (a ValueError).
            # Verify both the public exception and its specific underlying cause.
            assert str(exc)=="Invalid source quantity or cost."
            assert isinstance(exc.__cause__,ReturnPolicyError)
            assert str(exc.__cause__)=="Nonintegral source quantity or cent amount."
        else:
            raise AssertionError("Fractional physical return evidence accepted")
    finally:
        frappe.db.rollback()
    assert full()==before
    frappe.db.rollback()
    result=as_actor(actor,lambda:submit_return(slip,2,new_return),commit=True)
    assert result==dict(name=new_return,submitted=1)
    receipt=frappe.get_doc(record_dt,new_return)
    assert receipt.original_issue==state["issue"] and receipt.returned_qty==2 and receipt.returned_cost_cents==25000
    assert receipt.expense_revision==state["approved"]["Expense"] and receipt.center_revision==state["approved"]["Center"]
    balance(19,2)
    after_return=full()
    frappe.db.rollback()
    ctx=as_actor(actor,lambda:get_return_context(slip))
    assert (ctx["issued_qty"],ctx["returned_qty"],ctx["remaining_qty"],ctx["unit_cost_cents"])==(3,2,1,12500)
    assert len(ctx["records"])==2 and sum(not row["reversed"] for row in ctx["records"])==1
    denied(actor,lambda:submit_reversal(slip,new_return,new_reversal,"Synthetic same actor denial"),"different authorized employee")
    denied(actor,lambda:submit_return(slip,2,"ci-fractional-regression-excess-001"),"within the unreturned")
    assert full()==after_return
    frappe.db.rollback()
    print("CCPC_FRACTIONAL_RETURN_POST_PASS: two whole units returned at historical PHP250, prior reversed history retained, over-return and same-actor reversal denied",flush=True)
    result=as_actor(peer,lambda:submit_reversal(slip,new_return,new_reversal,"Synthetic fractional billing compatibility rehearsal"),commit=True)
    assert result==dict(name=new_reversal,submitted=1)
    rev=frappe.get_doc(reversal_dt,new_reversal)
    assert rev.material_return==new_return and rev.reversed_cost_cents==25000
    balance(17,0)
    for voucher,qty,expense in ((receipt.receipt,2,-250),(rev.compensation,-2,250)):
        sle=frappe.get_all("Stock Ledger Entry",filters={"voucher_no":voucher,"is_cancelled":0},fields=["*"])
        assert len(sle)==1 and sle[0].actual_qty==qty and sle[0].stock_value_difference==qty*125
        assert sle[0].company==state["company"] and sle[0].item_code==state["item"] and sle[0].warehouse==state["warehouse"]
        gl=frappe.get_all("GL Entry",filters={"voucher_type":"Stock Entry","voucher_no":voucher,"is_cancelled":0},fields=["*"])
        assert gl and all(g.company==state["company"] for g in gl)
        assert sum(_integer(g.debit,100) for g in gl)==sum(_integer(g.credit,100) for g in gl)==25000
        assert sum(_integer(g.debit,100)-_integer(g.credit,100) for g in gl if
            g.account==state["account"] and g.department==state["department"] and g.cost_center==state["center"])==expense*100
    after=full()
    for dt in ("Stock Entry","Stock Entry Detail","Stock Ledger Entry","GL Entry","Equipment Registry",
               "CCPC Expense Mapping Revision","CCPC Center Mapping Revision","CCPC Mapping Decision Use",record_dt,reversal_dt):
        current={row["name"]:row for row in after[dt]}
        assert all(current.get(row["name"])==row for row in before[dt]),dt
    assert len(after[record_dt])==len(after[reversal_dt])==2
    frappe.db.rollback()
    ctx=as_actor(peer,lambda:get_return_context(slip))
    assert (ctx["issued_qty"],ctx["returned_qty"],ctx["remaining_qty"])==(3,0,3)
    assert len(ctx["records"])==2 and all(row["reversed"] for row in ctx["records"])
    denied(peer,lambda:submit_reversal(slip,new_return,"ci-fractional-regression-replay-001","Synthetic replay"),"already reversed")
    assert full()==after
    frappe.db.rollback()
    print("CCPC_FRACTIONAL_RETURN_REVERSAL_PASS: independent native PHP250 compensation, exact SLE/GL, restored Bin, historical rows and replay protection",flush=True)


def historical_approval_snapshot():
    data=snapshot()
    for dt in ("Intercompany Material Billing Batch","Intercompany Material Billing Item",
               "CCPC Material Return","CCPC Material Return Reversal",
               "Sales Invoice","Sales Invoice Item","Purchase Invoice","Purchase Invoice Item",
               "Payment Ledger Entry"):
        data[dt]=frappe.get_all(dt,fields=["*"],order_by="name")
    return normalize(data)


def historical_approval_path(state_path):
    return state_path.with_name("ccpc-historical-billing-approval.json")


def capture_historical_approval(state_path):
    """Capture real prior-version approval before switching the hosted checkout."""
    state=json.loads(state_path.read_text())
    data=historical_approval_snapshot()
    batch_dt="Intercompany Material Billing Batch"
    item_dt="Intercompany Material Billing Item"
    assert len(data[batch_dt])==len(data[item_dt])==1
    batch=data[batch_dt][0]
    assert batch["issuing_company"]==state["company"]
    assert batch["requesting_company"]=="CI Synthetic Beta"
    assert batch["status"]=="Approved" and batch["total_amount"]==250
    assert batch["owner"]=="ci-billing-maker@example.invalid"
    assert batch["approved_by"]==batch["finalized_by"]=="ci-billing-checker@example.invalid"
    assert batch["approved_on"]==batch["finalized_on"]
    assert len(batch["review_approval_digest"])==64
    assert not batch["sales_invoice"] and not batch["purchase_invoice"]
    assert data[item_dt][0]["parent"]==batch["name"]
    assert data[item_dt][0]["quantity"]==2
    fd=os.open(historical_approval_path(state_path),os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,"w") as stream:
        json.dump(data,stream,sort_keys=True,separators=(",",":"))
    frappe.db.rollback()
    print("CCPC_HISTORICAL_APPROVAL_CAPTURE_PASS: prior application committed exact frozen source and Finance approval before checkout switch",flush=True)


def verify_historical_approval(state_path):
    """Revalidate original approval against new exact-quantity code, no writes."""
    from datetime import datetime,timedelta
    from unittest.mock import patch
    from frappe.utils import getdate
    from ccpcerp.ccpc_erp import intercompany_invoice_drafts as service
    prior=json.loads(historical_approval_path(state_path).read_text())
    assert historical_approval_snapshot()==prior
    batch_dt="Intercompany Material Billing Batch"
    original=prior[batch_dt][0]
    issuing,requesting=original["issuing_company"],original["requesting_company"]
    keys=("ccpc_intercompany_batch_review_pairs","ccpc_intercompany_invoice_draft_review_pairs")
    assert not any(frappe.conf.get(key) for key in keys)
    for key in keys:
        frappe.conf[key]=[[issuing,requesting]]
    frappe.db.rollback()
    try:
        frappe.set_user(original["approved_by"])
        clock=datetime.combine(getdate(original["period_end"])+timedelta(days=1),datetime.min.time()).replace(hour=10)
        with patch.object(service,"now_datetime",return_value=clock):
            approved,total=service._approved(original["name"])
            assert total==25000 and approved.review_approval_digest==original["review_approval_digest"]
            assert approved.owner==original["owner"] and approved.approved_by==original["approved_by"]
    finally:
        frappe.db.rollback()
        frappe.set_user("Administrator")
        for key in keys:
            frappe.conf.pop(key,None)
        frappe.db.rollback()
    assert historical_approval_snapshot()==prior
    frappe.db.rollback()
    print("CCPC_HISTORICAL_APPROVAL_REVALIDATION_PASS: previous version approval accepted by new version unchanged, no reapproval or financial writes",flush=True)


def verify_historical_approval_final(state_path):
    """Ensure full subsequent posting and correction retain old approval evidence."""
    prior=json.loads(historical_approval_path(state_path).read_text())
    after=historical_approval_snapshot()
    dt="Intercompany Material Billing Batch"
    assert len(after[dt])==1 and len(prior[dt])==1
    original,current=prior[dt][0],after[dt][0]
    assert current["name"]==original["name"] and current["status"]=="Invoiced"
    assert current["sales_invoice"] and current["purchase_invoice"]
    for field in ("owner","approved_by","approved_on","finalized_by","finalized_on",
                  "review_approval_digest","review_scope_key","billing_month","period_start","period_end",
                  "issuing_company","requesting_company","line_count","total_amount"):
        assert current[field]==original[field],field
    for table in ("Intercompany Material Billing Item","Stock Entry","Stock Entry Detail",
                  "Stock Ledger Entry","Bin","Withdrawal Slip","Withdrawal Slip Item",
                  "CCPC Material Return","CCPC Material Return Reversal","Equipment Registry",
                  "CCPC Expense Mapping Revision","CCPC Center Mapping Revision","CCPC Mapping Decision Use"):
        assert after[table]==prior[table],table
    for table in ("GL Entry","Payment Ledger Entry"):
        rows={row["name"]:row for row in after[table]}
        assert all(rows.get(row["name"])==row for row in prior[table]),table
    correction=frappe.get_doc("CCPC Billing Correction Request","ci-full-correction-001")
    assert correction.status=="Posted" and correction.billing_batch==current["name"]
    assert correction.amount_cents==25000
    for invoice,original_name,note in (("Sales Invoice",current["sales_invoice"],correction.credit_note),
                                       ("Purchase Invoice",current["purchase_invoice"],correction.debit_note)):
        assert frappe.db.get_value(invoice,original_name,"outstanding_amount")==0
        assert frappe.db.get_value(invoice,note,"docstatus")==1
    frappe.db.rollback()
    print("CCPC_HISTORICAL_APPROVAL_FINAL_PASS: original Finance approval and source evidence unchanged through native posting and correction",flush=True)


def ordinary_accounting_regression(state_path):
    """Native ordinary accounting alongside committed protected fractional billing."""
    from unittest.mock import patch
    from frappe.utils import getdate
    from frappe.utils.background_jobs import execute_job
    from erpnext.setup.setup_wizard.operations.install_fixtures import get_preset_records
    from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry
    from erpnext.accounts.doctype.repost_accounting_ledger import repost_accounting_ledger as accounting
    from erpnext.accounts.doctype.repost_payment_ledger import repost_payment_ledger as payments
    from ccpcerp.ccpc_erp.intercompany_payment_guard import _protected_links
    from ccpcerp.ccpc_erp.intercompany_repost_guard import _PAYMENT_REPOST_METHOD
    state=json.loads(state_path.read_text())
    issuer,buyer=state["company"],"CI Synthetic Beta"
    batch=frappe.get_doc("Intercompany Material Billing Batch",frappe.db.get_value(
        "Intercompany Material Billing Batch",{"issuing_company":issuer,"requesting_company":buyer},"name"))
    assert batch.status=="Invoiced" and batch.total_amount==575
    correction=frappe.get_doc("CCPC Billing Correction Request","ci-multi-source-correction-001")
    assert correction.status=="Posted" and correction.amount_cents==57500
    day=getdate(batch.period_end)
    cash=native_correction_cash_accounts((issuer,buyer))
    for row in get_preset_records("Philippines"):
        if row.get("doctype")=="Party Type" and row.get("party_type") in ("Customer","Supplier"):
            if not frappe.db.exists("Party Type",row["party_type"]):
                frappe.get_doc(row).insert()
    for party,kind in (("Customer","Receivable"),("Supplier","Payable")):
        assert frappe.db.get_value("Party Type",party,"account_type")==kind
    settings=frappe.get_single("Accounts Settings")
    for kind in ("Sales Invoice","Purchase Invoice","Payment Entry","Journal Entry"):
        if not any(row.document_type==kind for row in settings.repost_allowed_types):
            settings.append("repost_allowed_types",dict(document_type=kind))
    settings.save()
    frappe.db.commit()
    frappe.clear_cache()
    tables=("Intercompany Material Billing Batch","Intercompany Material Billing Item",
        "CCPC Billing Correction Request","CCPC Material Return","CCPC Material Return Reversal",
        "Stock Entry","Stock Entry Detail","Stock Ledger Entry","Bin","Withdrawal Slip","Withdrawal Slip Item",
        "Sales Invoice","Sales Invoice Item","Purchase Invoice","Purchase Invoice Item",
        "GL Entry","Payment Ledger Entry","Advance Payment Ledger Entry","Payment Entry","Payment Entry Reference",
        "Journal Entry","Journal Entry Account")
    def full():
        return normalize({dt:frappe.get_all(dt,fields=["*"],order_by="name") for dt in tables})
    before=full()
    frappe.db.rollback()
    # Separate ordinary non-stock item and external parties, not protected
    # recharge masters or internal intercompany party identities.
    stock=frappe.get_doc("Item",state["item"])
    item=frappe.get_doc(dict(doctype="Item",item_code="CI-ORDINARY-ACCOUNTING-SERVICE",
        item_name="Synthetic ordinary service",item_group=stock.item_group,stock_uom=stock.stock_uom,
        is_stock_item=0,is_sales_item=1,is_purchase_item=1)).insert()
    def account(company,label,root,kind):
        parent=frappe.db.get_value("Account",{"company":company,"root_type":root,"is_group":1,"disabled":0},"name")
        assert parent
        return frappe.get_doc(dict(doctype="Account",company=company,account_name=label,parent_account=parent,
            account_type=kind,account_currency="PHP",is_group=0)).insert().name
    ordinary={}
    for sales,company in ((True,issuer),(False,buyer)):
        party_dt="Customer" if sales else "Supplier"
        party_account=account(company,"CI Ordinary Receivable" if sales else "CI Ordinary Payable",
                              "Asset" if sales else "Liability","Receivable" if sales else "Payable")
        nominal=account(company,"CI Ordinary Service Income" if sales else "CI Ordinary Service Expense",
                        "Income" if sales else "Expense","")
        group=frappe.db.get_value(party_dt+" Group",{"is_group":0},"name")
        values=dict(doctype=party_dt,accounts=[dict(company=company,account=party_account)])
        values[party_dt.lower()+"_name"]="CI Ordinary External "+party_dt
        values[party_dt.lower()+"_group"]=group
        if sales:
            values.update(customer_type="Company",territory="Philippines",is_internal_customer=0)
        else:
            values.update(supplier_type="Company",is_internal_supplier=0)
        party=frappe.get_doc(values).insert()
        assert not party.get("is_internal_customer") and not party.get("is_internal_supplier")
        ordinary[sales]=(company,party.name,party_account,nominal)
    frappe.db.commit()
    def outstanding(invoice,amount):
        assert frappe.db.get_value(invoice.doctype,invoice.name,"outstanding_amount")==amount
    def active_allocation(invoice,kind,name,amount):
        rows=frappe.get_all("Payment Ledger Entry",filters={"voucher_type":kind,"voucher_no":name,
            "against_voucher_type":invoice.doctype,"against_voucher_no":invoice.name,"delinked":0},
            fields=["amount","amount_in_account_currency"])
        assert sum(row.amount for row in rows)==sum(row.amount_in_account_currency for row in rows)==-amount
    def invariant():
        current=full()
        for dt in tables:
            if dt in ("Intercompany Material Billing Batch","Intercompany Material Billing Item",
                      "CCPC Billing Correction Request","CCPC Material Return","CCPC Material Return Reversal",
                      "Stock Entry","Stock Entry Detail","Stock Ledger Entry","Bin","Withdrawal Slip","Withdrawal Slip Item"):
                assert current[dt]==before[dt],dt
            else:
                rows={row["name"]:row for row in current[dt]}
                assert all(rows.get(row["name"])==row for row in before[dt]),dt
    def make_invoice(sales):
        company,party,party_account,nominal=ordinary[sales]
        center=frappe.db.get_value("Company",company,"cost_center")
        row=dict(item_code=item.name,qty=2,rate=125,uom=item.stock_uom,conversion_factor=1,cost_center=center)
        row["income_account" if sales else "expense_account"]=nominal
        if not sales:
            row["department"]=batch.items[0].requesting_department
        values=dict(doctype="Sales Invoice" if sales else "Purchase Invoice",company=company,
            posting_date=day,currency="PHP",update_stock=0,ignore_pricing_rule=1,taxes=[],items=[row])
        values["customer" if sales else "supplier"]=party
        values["debit_to" if sales else "credit_to"]=party_account
        doc=frappe.get_doc(values).insert()
        doc.submit()
        assert doc.docstatus==1 and doc.grand_total==250 and not doc.update_stock
        assert not any(_protected_links(doc.doctype,doc.name))
        outstanding(doc,250)
        return doc
    targets={issuer:[],buyer:[]}
    for sales in (True,False):
        for kind in ("Payment Entry","Journal Entry"):
            invoice=make_invoice(sales)
            bank=cash[invoice.company]
            direct=(native_correction_payment(invoice,125,bank) if kind=="Payment Entry"
                    else native_correction_journal(invoice,125,bank))
            active_allocation(invoice,kind,direct,125)
            frappe.get_doc(kind,direct).cancel()
            outstanding(invoice,250)
            active_allocation(invoice,kind,direct,0)
            print("CCPC_ORDINARY_DIRECT_PASS:"+invoice.doctype+":"+kind,flush=True)
            if kind=="Payment Entry":
                pe=get_payment_entry(invoice.doctype,invoice.name,party_amount=125,bank_account=bank,reference_date=day)
                pe.posting_date=day
                pe.reference_date=day
                pe.reference_no="CI-ORDINARY-ADVANCE"
                pe.set("references",[])
                pe.insert()
                pe.submit()
                assert pe.unallocated_amount==125
                name=pe.name
            else:
                name=native_correction_journal(invoice,125,bank,unallocated=True)
            outstanding(invoice,250)
            recon=frappe.get_doc(dict(doctype="Payment Reconciliation",company=invoice.company,
                party_type="Customer" if sales else "Supplier",party=invoice.customer if sales else invoice.supplier,
                receivable_payable_account=invoice.debit_to if sales else invoice.credit_to,
                payment_name=name,invoice_name=invoice.name,payment_limit=50,invoice_limit=50))
            recon.get_unreconciled_entries()
            pay=next(row for row in recon.payments if row.reference_type==kind and row.reference_name==name)
            inv=next(row for row in recon.invoices if row.invoice_type==invoice.doctype and row.invoice_number==invoice.name)
            assert pay.amount==125 and inv.outstanding_amount==250
            recon.allocate_entries(dict(payments=[pay.as_dict()],invoices=[inv.as_dict()]))
            assert len(recon.allocation)==1 and recon.allocation[0].allocated_amount==125
            try:
                recon.reconcile()
            finally:
                frappe.flags.ignore_party_validation=False
            outstanding(invoice,125)
            active_allocation(invoice,kind,name,125)
            unrecon=frappe.get_doc(dict(doctype="Unreconcile Payment",company=invoice.company,
                voucher_type=kind,voucher_no=name))
            unrecon.add_references()
            assert len(unrecon.allocations)==1 and unrecon.allocations[0].reference_name==invoice.name
            unrecon.insert()
            unrecon.submit()
            assert unrecon.docstatus==1 and frappe.db.get_value("Unreconcile Payment Entries",unrecon.allocations[0].name,"unlinked")
            outstanding(invoice,250)
            active_allocation(invoice,kind,name,0)
            frappe.get_doc(kind,name).cancel()
            outstanding(invoice,250)
            print("CCPC_ORDINARY_RECONCILIATION_PASS:"+invoice.doctype+":"+kind,flush=True)
            linked=(native_correction_payment(invoice,125,bank) if kind=="Payment Entry"
                    else native_correction_journal(invoice,125,bank))
            targets[invoice.company].extend([(invoice.doctype,invoice.name),(kind,linked)])
            frappe.db.commit()
            invariant()
            frappe.db.rollback()
    # Compare active ledger economics, not row IDs that native repost replaces.
    def semantics(vouchers):
        data={}
        for dt,name in vouchers:
            gl=frappe.get_all("GL Entry",filters={"voucher_type":dt,"voucher_no":name,"is_cancelled":0},
                fields=["account","company","party_type","party","cost_center","department","debit","credit",
                        "debit_in_account_currency","credit_in_account_currency","account_currency"])
            ple=frappe.get_all("Payment Ledger Entry",filters={"voucher_type":dt,"voucher_no":name,"delinked":0},
                fields=["company","account","party_type","party","against_voucher_type","against_voucher_no",
                        "amount","amount_in_account_currency","account_currency"])
            assert gl
            data[(dt,name)]=(sorted(tuple(str(v) for v in row.values()) for row in gl),
                             sorted(tuple(str(v) for v in row.values()) for row in ple))
        return data
    for company,vouchers in targets.items():
        economic=semantics(vouchers)
        rows=[dict(voucher_type=dt,voucher_no=name) for dt,name in vouchers]
        # Only asynchronous queue scheduling is intercepted in hosted CI.
        # The native submit hooks, worker, and ledger operations all execute.
        repost=frappe.get_doc(dict(doctype="Repost Accounting Ledger",company=company,
            delete_cancelled_entries=1,vouchers=rows)).insert()
        with patch.object(accounting,"_enqueue_repost") as queued:
            repost.submit()
            queued.assert_called_once_with(repost.name)
        try:
            accounting.repost(repost.name,commit=False)
        finally:
            frappe.flags.through_repost_accounting_ledger=False
        repost.reload()
        assert repost.status=="Completed" and all(row.status=="Reposted" for row in repost.vouchers)
        assert semantics(vouchers)==economic
        frappe.db.commit()
        invariant()
        frappe.db.rollback()
        for dispatch in ("job","endpoint"):
            repost=frappe.get_doc(dict(doctype="Repost Payment Ledger",company=company,posting_date=day,
                add_manually=1,repost_vouchers=[dict(voucher_type=dt,voucher_no=name) for dt,name in vouchers])).insert()
            with patch.object(payments,"execute_repost_payment_ledger") as queued:
                repost.submit()
                queued.assert_called_once_with(repost.name)
            frappe.db.commit()
            if dispatch=="job":
                execute_job(site=SITE,method=_PAYMENT_REPOST_METHOD,event=None,job_name="ci-ordinary-repost",
                    kwargs={"docname":repost.name},user="Administrator",is_async=False)
            else:
                endpoint=frappe.override_whitelisted_method(_PAYMENT_REPOST_METHOD)
                assert endpoint=="ccpcerp.ccpc_erp.intercompany_repost_guard.start_payment_ledger_repost"
                frappe.call(endpoint,docname=repost.name)
                frappe.db.commit()
            assert frappe.db.get_value(repost.doctype,repost.name,"repost_status")=="Completed"
            assert semantics(vouchers)==economic
            invariant()
            frappe.db.rollback()
        for dt,name in vouchers:
            if dt in ("Sales Invoice","Purchase Invoice"):
                assert frappe.db.get_value(dt,name,"outstanding_amount")==125
        print("CCPC_ORDINARY_REPOST_PASS:"+("sales" if company==issuer else "purchase")+
              ": native accounting worker and payment job/endpoint exact active ledgers",flush=True)
    invariant()
    frappe.db.rollback()
    print("CCPC_ORDINARY_ACCOUNTING_ISOLATION_PASS: all prior protected financial and stock evidence unchanged",flush=True)


def populated_billing_migration(state_path):
    """Run native migration twice on the populated, isolated candidate site."""
    from frappe.migrate import SiteMigration
    from ccpcerp.ccpc_erp.finance_doctype_security import PROTECTED_FINANCE_DOCTYPES
    from ccpcerp.ccpc_erp.intercompany_billing_authority import (
        PREPARER_ROLE,CHECKER_ROLE,require_billing_actor,
    )
    from ccpcerp.ccpc_erp import intercompany_billing_api as api
    state=json.loads(state_path.read_text())
    issuer,buyer=state["company"],"CI Synthetic Beta"
    maker,checker="ci-billing-maker@example.invalid","ci-billing-checker@example.invalid"
    private=("CCPC Material Return","CCPC Material Return Reversal","CCPC Billing Correction Request",
             *PROTECTED_FINANCE_DOCTYPES)
    parents=set(TABLES)|set(private)|{
        "Intercompany Material Billing Batch","Intercompany Material Billing Item",
        "Sales Invoice","Sales Invoice Item","Purchase Invoice","Purchase Invoice Item",
        "Payment Ledger Entry","Advance Payment Ledger Entry","Payment Entry","Payment Entry Reference",
        "Journal Entry","Journal Entry Account","Unreconcile Payment","Unreconcile Payment Entries",
        "Repost Accounting Ledger","Repost Payment Ledger",
        "Company","Account","Cost Center","Customer","Supplier","Party Account","Item","UOM","Warehouse","Department",
    }
    # Include the real native child tables from the pinned DocType metadata.
    # No invented names or omission of tax, advance, accounting or repost rows.
    tables=set(parents)
    for dt in sorted(parents):
        assert frappe.db.table_exists(dt),dt
        for field in frappe.get_meta(dt).fields:
            if field.fieldtype in ("Table","Table MultiSelect") and field.options:
                assert frappe.db.table_exists(field.options),dt+":"+field.options
                tables.add(field.options)
    tables=tuple(sorted(tables))
    def full():
        return normalize({dt:frappe.get_all(dt,fields=["*"],order_by="name") for dt in tables})
    def patch_logs():
        return normalize(frappe.get_all("Patch Log",fields=["*"],order_by="name"))
    def authority_snapshot():
        return normalize({
            "roles":frappe.get_all("Has Role",filters={"parenttype":"User","role":["in",
                [PREPARER_ROLE,CHECKER_ROLE,"Stockroom Personnel"]]},fields=["parent","role"],order_by="parent asc,role asc"),
            "company_grants":frappe.get_all("User Permission",filters={"allow":"Company"},
                fields=["user","allow","for_value","apply_to_all_doctypes","applicable_for"],order_by="user asc,for_value asc,name asc"),
        })
    def schema_and_access():
        assert set(frappe.get_installed_apps())=={"frappe","erpnext","ccpcerp"}
        assert frappe.conf.pause_scheduler and frappe.conf.disable_scheduler
        assert not any(v for k,v in frappe.conf.items() if k.startswith("ccpc_intercompany_") and "_review_" in k)
        assert not frappe.conf.get("ccpc_intercompany_recharge_review_item")
        assert not frappe.conf.get("ccpc_intercompany_recharge_review_items_by_uom")
        expected_indexes={
            "CCPC Material Return":("request_id","receipt"),
            "CCPC Material Return Reversal":("request_id","material_return","compensation"),
            "Intercompany Material Billing Batch":("review_scope_key",),
            "Intercompany Material Billing Item":("stock_entry_detail",),
            "CCPC Billing Correction Request":("request_id","billing_batch","sales_invoice","purchase_invoice","credit_note","debit_note"),
        }
        for dt,fields in expected_indexes.items():
            rows=frappe.db.sql("SHOW INDEX FROM "+chr(96)+"tab"+dt+chr(96),as_dict=True)
            for field in fields:
                names={r.Key_name for r in rows if r.Column_name==field and int(r.Non_unique)==0
                    and int(r.Seq_in_index)==1 and r.Sub_part is None}
                assert any(sum(r.Key_name==key for r in rows)==1 for key in names),dt+":"+field
        for dt in private:
            assert not frappe.get_meta(dt).permissions,dt
            assert not frappe.db.count("Custom DocPerm",{"parent":dt}),dt
        page=frappe.get_doc("Page","ccpc-intercompany-billing")
        assert page.standard=="Yes" and {row.role for row in page.roles}=={PREPARER_ROLE,CHECKER_ROLE}
        page.load_assets()
        assert "ccpcerp.ccpc_erp.intercompany_billing_api." in page.script
        assert "ccpcBillingColumns" in page.script
        try:
            for actor,role,api_role in ((maker,PREPARER_ROLE,"preparer"),(checker,CHECKER_ROLE,"checker")):
                frappe.set_user(actor)
                assert require_billing_actor(role,issuer,buyer)==actor
                assert frappe.get_doc("Page",page.name).is_permitted()
                assert api.list_billing_pairs(api_role)==[]
                try:
                    api.get_billing_context(issuer,buyer,str(batch.billing_month),api_role)
                except frappe.PermissionError as exc:
                    assert "interface review is disabled" in str(exc)
                else:
                    raise AssertionError("Migration enabled billing scope")
                frappe.db.rollback()
            frappe.set_user("ci-billing-only_issuer@example.invalid")
            try:
                require_billing_actor(PREPARER_ROLE,issuer,buyer)
            except frappe.PermissionError as exc:
                assert "permissions for a required Company" in str(exc)
            else:
                raise AssertionError("Migration widened Company authority")
            frappe.db.rollback()
            frappe.set_user("ci-billing-system_manager@example.invalid")
            assert not frappe.get_doc("Page",page.name).is_permitted()
        finally:
            frappe.db.rollback()
            frappe.set_user("Administrator")
            frappe.db.rollback()
    batch=frappe.get_doc("Intercompany Material Billing Batch",frappe.db.get_value(
        "Intercompany Material Billing Batch",{"issuing_company":issuer,"requesting_company":buyer},"name"))
    assert batch.status=="Invoiced" and batch.total_amount==575 and len(batch.items)==3
    correction=frappe.get_doc("CCPC Billing Correction Request","ci-multi-source-correction-001")
    assert correction.status=="Posted" and correction.amount_cents==57500
    assert len(batch.review_approval_digest)==64 and len(correction.approval_digest)==64
    for dt,original,note in (("Sales Invoice",batch.sales_invoice,correction.credit_note),
                             ("Purchase Invoice",batch.purchase_invoice,correction.debit_note)):
        assert frappe.db.get_value(dt,original,"outstanding_amount")==0
        assert frappe.db.get_value(dt,note,"docstatus")==1
        ordinary=frappe.get_all(dt,filters={"docstatus":1,"name":["not in",[original,note]]},
            fields=["name","outstanding_amount","grand_total"])
        assert len(ordinary)==2 and all(row.outstanding_amount==125 and row.grand_total==250 for row in ordinary)
    assert frappe.db.count("CCPC Material Return")==frappe.db.count("CCPC Material Return Reversal")==2
    assert frappe.db.count("Unreconcile Payment",{"docstatus":1})==4
    assert frappe.db.count("Repost Accounting Ledger",{"docstatus":1,"status":"Completed"})==2
    assert frappe.db.count("Repost Payment Ledger",{"docstatus":1,"repost_status":"Completed"})==4
    schema_and_access()
    before=full()
    rights=authority_snapshot()
    logs=patch_logs()
    config_path=Path(SITE)/"site_config.json"
    original_config=config_path.read_bytes()
    row_count=sum(len(rows) for rows in before.values())
    frappe.db.rollback()
    print("CCPC_POPULATED_MIGRATION_BASELINE_PASS: "+str(len(tables))+" datasets and "+str(row_count)+" rows",flush=True)
    for attempt in (1,2):
        # Native migration runs all apps, patches, fixtures, jobs and hooks.
        # Only asynchronous search indexing is skipped, as in the prior
        # accepted hosted migration. Never skip a failed patch.
        SiteMigration(skip_failing=False,skip_search_index=True,skip_fixtures=False).run(None)
        connect()
        assert config_path.read_bytes()==original_config
        after=full()
        for dt in tables:
            assert after[dt]==before[dt],"Native migration altered protected dataset: "+dt
        assert authority_snapshot()==rights
        current=patch_logs()
        by_name={row["name"]:row for row in current}
        assert all(by_name.get(row["name"])==row for row in logs)
        old_names={row["name"] for row in logs}
        assert not any(row.get("skipped") for row in current if row["name"] not in old_names)
        if attempt==2:
            assert current==logs,"Repeat migration added Patch Log rows"
        logs=current
        frappe.db.rollback()
        schema_and_access()
        assert full()==before
        frappe.db.rollback()
        print("CCPC_POPULATED_MIGRATION_PASS:"+str(attempt)+": exact protected records, 13 unique indexes, native Page/authority and configuration preserved",flush=True)
    print("CCPC_POPULATED_MIGRATION_REPEAT_PASS: two complete native migrations, no business or approval changes",flush=True)


if __name__ == "__main__":
    import subprocess
    assert os.environ.get("GITHUB_ACTIONS") == "true"
    assert os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
    assert os.environ.get("GITHUB_REPOSITORY") == "ccpcerp/ccpc-frappe-deployment"
    assert os.environ.get("GITHUB_REF") == "refs/heads/review/production-background-processing-2026-12-11"
    mode, filename = sys.argv[1:]
    assert mode in ("seed", "upgrade", "billing-authority", "cross-company-issue", "billing-source", "billing-batch", "billing-approval", "late-issue-fixture", "late-issue-guard", "invoice-drafts", "invoice-posting", "correction-preflight", "correction-request", "correction-drafts", "correction-posting", "payment-first", "billing-desk", "multi-source", "mixed-source", "mixed-uom", "fractional", "fractional-return-regression", "legacy-billing-batch", "legacy-late-issue-fixture", "legacy-billing-approval", "historical-approval-capture", "historical-approval-verify", "historical-approval-final", "ordinary-accounting", "configuration-drift", "populated-migration")
    assert subprocess.check_output(["git","-C","../apps/ccpcerp","rev-parse","HEAD"],text=True).strip() == ({"seed":OLD,"upgrade":NEW,"billing-authority":"cf03e734be2b307249a0a15bd85a088f3d7b9777","cross-company-issue":"cf03e734be2b307249a0a15bd85a088f3d7b9777","billing-source":"cf03e734be2b307249a0a15bd85a088f3d7b9777","billing-batch":"cf03e734be2b307249a0a15bd85a088f3d7b9777","billing-approval":"cf03e734be2b307249a0a15bd85a088f3d7b9777","late-issue-fixture":"cf03e734be2b307249a0a15bd85a088f3d7b9777","late-issue-guard":"cf03e734be2b307249a0a15bd85a088f3d7b9777","invoice-drafts":"cf03e734be2b307249a0a15bd85a088f3d7b9777","invoice-posting":"cf03e734be2b307249a0a15bd85a088f3d7b9777","correction-preflight":"cf03e734be2b307249a0a15bd85a088f3d7b9777","correction-request":"cf03e734be2b307249a0a15bd85a088f3d7b9777","correction-drafts":"cf03e734be2b307249a0a15bd85a088f3d7b9777","correction-posting":"cf03e734be2b307249a0a15bd85a088f3d7b9777","payment-first":"cf03e734be2b307249a0a15bd85a088f3d7b9777","billing-desk":"cf03e734be2b307249a0a15bd85a088f3d7b9777","multi-source":"cf03e734be2b307249a0a15bd85a088f3d7b9777","mixed-source":"cf03e734be2b307249a0a15bd85a088f3d7b9777","mixed-uom":"cf03e734be2b307249a0a15bd85a088f3d7b9777","fractional":"cf03e734be2b307249a0a15bd85a088f3d7b9777","fractional-return-regression":"cf03e734be2b307249a0a15bd85a088f3d7b9777","legacy-billing-batch":"86462555b5e723b2ba0603c4888c429c14f1e4e4","legacy-late-issue-fixture":"86462555b5e723b2ba0603c4888c429c14f1e4e4","legacy-billing-approval":"86462555b5e723b2ba0603c4888c429c14f1e4e4","historical-approval-capture":"86462555b5e723b2ba0603c4888c429c14f1e4e4","historical-approval-verify":"cf03e734be2b307249a0a15bd85a088f3d7b9777","historical-approval-final":"cf03e734be2b307249a0a15bd85a088f3d7b9777","ordinary-accounting":"cf03e734be2b307249a0a15bd85a088f3d7b9777","configuration-drift":"cf03e734be2b307249a0a15bd85a088f3d7b9777","populated-migration":"cf03e734be2b307249a0a15bd85a088f3d7b9777"}[mode])
    state_path = Path(filename)
    assert state_path.parent.resolve() == Path(os.environ["RUNNER_TEMP"]).resolve()
    connect()
    try:
        {"seed":seed,"upgrade":upgrade,"billing-authority":billing_authority,"cross-company-issue":cross_company_issue,"billing-source":billing_source,"billing-batch":billing_batch,"billing-approval":billing_approval,"late-issue-fixture":prepare_late_issue_fixture,"late-issue-guard":late_issue_guard,"invoice-drafts":paired_invoice_drafts,"invoice-posting":paired_invoice_posting,"correction-preflight":billing_correction_preflight,"correction-request":correction_request,"correction-drafts":correction_drafts,"correction-posting":correction_posting,"payment-first":payment_first_correction,"billing-desk":billing_desk,"multi-source":multi_source_billing,"mixed-source":mixed_source_billing,"mixed-uom":mixed_uom_billing,"fractional":fractional_billing,"fractional-return-regression":fractional_return_regression,"legacy-billing-batch":billing_batch,"legacy-late-issue-fixture":prepare_late_issue_fixture,"legacy-billing-approval":billing_approval,"historical-approval-capture":capture_historical_approval,"historical-approval-verify":verify_historical_approval,"historical-approval-final":verify_historical_approval_final,"ordinary-accounting":ordinary_accounting_regression,"configuration-drift":configuration_drift_billing,"populated-migration":populated_billing_migration}[mode](state_path)
    finally:
        frappe.destroy()
