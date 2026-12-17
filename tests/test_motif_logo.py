import unittest
import numpy as np
import pandas as pd
from analysis.motif_logo import compute
class LogoTests(unittest.TestCase):
 def df(self,values):return pd.DataFrame([{'motif_id':'fixture','position':i+1,**dict(zip('ACGT',v))} for i,v in enumerate(values)])
 def test_known_information(self):
  v,_=compute(self.df([[1,1,1,1],[4,0,0,0],[0,2,2,0]]),{'matrix_type':'counts'})
  np.testing.assert_allclose(v.information_bits,[0,2,1]);self.assertEqual(v.A_height[1],2);self.assertEqual(v.C_height[2],.5)
 def test_probability_scale(self):
  v,_=compute(self.df([[.1,.2,.3,.4]]),{'matrix_type':'probabilities','logo_scale':'probability'})
  self.assertAlmostEqual(v.filter(like='_height').sum(axis=1)[0],1)
 def test_reverse_complement(self):
  v,_=compute(self.df([[10,0,0,0],[0,0,10,0]]),{'matrix_type':'counts','reverse_complement':True})
  self.assertEqual(v.C_height[0],2);self.assertEqual(v.T_height[1],2)
 def test_invalid_values(self):
  for val in [[0,0,0,0],[-1,2,3,4],[float('nan'),1,2,3],[float('inf'),1,2,3],[1.5,1,2,3]]:
   with self.subTest(val=val),self.assertRaises(ValueError):compute(self.df([val]),{'matrix_type':'counts'})
 def test_invalid_probability(self):
  with self.assertRaises(ValueError):compute(self.df([[1,1,1,1]]),{'matrix_type':'probabilities'})
 def test_invalid_positions(self):
  for pos in [[0,1],[1,1],[1,3],[1,2.5]]:
   d=self.df([[1,1,1,1]]*2);d.position=pos
   with self.subTest(pos=pos),self.assertRaises(ValueError):compute(d,{'matrix_type':'counts'})
 def test_explicit_type_and_selection(self):
  d=self.df([[1,1,1,1]])
  for p in [{},{'matrix_type':'pwm'},{'matrix_type':'counts','motif_ids':['absent']}]:
   with self.assertRaises(ValueError):compute(d,p)
 def test_limits(self):
  with self.assertRaises(ValueError):compute(self.df([[1,1,1,1]]*101),{'matrix_type':'counts'})
 def test_probability_rounding(self):
  v,_=compute(self.df([[.333333,.333333,.333333,0]]),{'matrix_type':'probabilities'})
  self.assertAlmostEqual(v.filter(like='_probability').sum(axis=1)[0],1)
if __name__=='__main__':unittest.main()
