CPYDCB   CSECT
         OPEN  (OUTDCB,(OUTPUT))
         PUT   OUTDCB,REC
         CLOSE (OUTDCB)
         BR    14
         COPY  DCBS
REC      DS    CL80
         END
