import unittest
from ccpc_billing_stage_b1 import validate_inserted_item, Stop

class NativeItemIdentityTests(unittest.TestCase):
    def row(self, **kw):
        return dict(dict(name="ITEM-00042",item_code="ITEM-00042",item_name="fixture",
            item_group="Fixture Group",stock_uom="Nos",is_stock_item=1,disabled=0,
            is_fixed_asset=0,has_serial_no=0,has_batch_no=0,valuation_method="Moving Average",
            is_sales_item=1,is_purchase_item=1),**kw)
    def verify(self, row, *, stock=True, old=()):
        return validate_inserted_item(row,label="fixture",group="Fixture Group",
            uom="Nos",is_stock=stock,original_names=old)
    def test_native_generated_and_manual_names(self):
        self.assertEqual(self.verify(self.row()),"ITEM-00042")
        self.assertEqual(self.verify(self.row(name="manual",item_code="manual")),"manual")
    def test_reused_identity_or_wrong_code(self):
        for row,old in ((self.row(),["ITEM-00042"]),(self.row(item_code="different"),[]),(None,[])):
            with self.assertRaises(Stop):
                self.verify(row,old=old)
    def test_source_attributes(self):
        for change in (dict(stock_uom="Kg"),dict(item_group="Other"),dict(item_name="Other"),
                       dict(valuation_method="FIFO"),dict(has_batch_no=1),dict(disabled=1)):
            with self.assertRaises(Stop):
                self.verify(self.row(**change))
    def test_recharge(self):
        self.assertEqual(self.verify(self.row(is_stock_item=0),stock=False),"ITEM-00042")
        for change in (dict(is_sales_item=0),dict(is_purchase_item=0),dict(is_fixed_asset=1)):
            with self.assertRaises(Stop):
                self.verify(self.row(is_stock_item=0,**change),stock=False)

if __name__=="__main__":
    unittest.main()
